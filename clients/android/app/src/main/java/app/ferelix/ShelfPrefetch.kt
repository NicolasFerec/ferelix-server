package app.ferelix

import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import coil3.imageLoader
import coil3.request.ImageRequest
import coil3.size.Scale
import kotlinx.coroutines.*

internal enum class ShelfLayout(val posterWidth: Dp, val headingStart: Dp, inset: Dp) {
    // The F starts 5 dp inside the 16 dp header inset. Cards add 3 dp of padding.
    Phone(118.dp, 21.dp, 18.dp),
    Regular(175.dp, 34.dp, 32.dp);

    val padding = PaddingValues(horizontal = inset, vertical = 10.dp)
    fun width(info: PosterInfo) = if (info.landscape) 207.dp else posterWidth
}

@Composable
internal fun shelfLayout(): ShelfLayout =
    if (mobile() && LocalConfiguration.current.smallestScreenWidthDp in 1..599)
        ShelfLayout.Phone
    else ShelfLayout.Regular

internal const val PosterAspect = 2f / 3
internal const val StillAspect = 16f / 9

internal val PosterInfo.aspect
    get() = if (landscape) StillAspect else PosterAspect

internal fun Density.artworkWidth(cardWidth: Dp) =
    cardWidth.roundToPx() - 2 * 3.dp.roundToPx()

// Keep the revision in the URL and the cache key. Older servers ignore the optional parameter.
internal fun Obj.cardPath(info: PosterInfo, width: Int): String {
    val path = info.url.ifBlank { str("poster") }
    if (
        width !in 1..300 ||
            info.landscape ||
            !path.startsWith("/api/v1/items/") ||
            !path.substringBefore('?').endsWith("/images/poster")
    )
        return path
    return path + if ('?' in path) "&card=true" else "?card=true"
}

internal fun ahead(first: Int, last: Int, count: Int, backwards: Boolean): IntProgression =
    if (backwards) first - 1 downTo maxOf(0, first - 4) else last + 1 until minOf(count, last + 5)

// Prepare only the active shelf. Scrolling by one card keeps the overlapping requests alive.
@Composable
internal fun ShelfPrefetch(
    api: Api,
    cards: List<Obj>,
    state: LazyListState,
    active: State<Boolean>,
    layout: ShelfLayout,
    home: Boolean,
) {
    val density = LocalDensity.current
    LaunchedEffect(api, cards, state, density, layout, home, active.value) {
        if (!active.value) return@LaunchedEffect
        val pending = mutableMapOf<Int, Job>()
        snapshotFlow {
            val visible = state.layoutInfo.visibleItemsInfo
            if (visible.isEmpty()) null
            else
                ahead(
                    visible.first().index,
                    visible.last().index,
                    cards.size,
                    state.lastScrolledBackward,
                )
        }
            .collect { indices ->
                if (indices == null) return@collect
                for (index in pending.keys.toList()) {
                    if (index !in indices) pending.remove(index)?.cancel()
                }
                for (index in indices) {
                    if (index in pending) continue
                    val card = cards.getOrNull(index) ?: continue
                    pending[index] =
                        launch(Dispatchers.IO) {
                            val info = card.posterInfo(home)
                            val width = density.artworkWidth(layout.width(info))
                            val url = api.art(card.cardPath(info, width)) ?: return@launch
                            val request =
                                ImageRequest.Builder(api.context)
                                    .data(url)
                                    .size(width, kotlin.math.round(width / info.aspect).toInt())
                                    .scale(Scale.FILL)
                                    .build()
                            api.context.imageLoader.execute(request)
                        }
                }
            }
    }
}
