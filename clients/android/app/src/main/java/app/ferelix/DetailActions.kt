package app.ferelix

import android.content.Intent
import android.widget.Toast
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.*
import androidx.compose.ui.focus.*
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.pluralStringResource
import androidx.compose.ui.semantics.*
import androidx.compose.ui.unit.*
import androidx.core.net.toUri
import kotlinx.coroutines.*
import kotlinx.serialization.json.*

@Composable
fun Stars(rating: Int, choose: (Int) -> Unit) {
    var preview by remember { mutableIntStateOf(0) }
    Row(Modifier.focusGroup()) {
        for (star in 1..5) {
            val label =
                if (star == rating) tr(R.string.clear_rating)
                else tr(R.string.your_rating) + " $star/5"
            val filled = star <= (if (preview > 0) preview else rating)
            Box(
                Modifier.size(24.dp)
                    .onFocusChanged {
                        if (it.isFocused) preview = star else if (preview == star) preview = 0
                    }
                    .semantics {
                        contentDescription = label
                        selected = star == rating
                    }
                    .border(1.dp, if (preview == star) Highlight else Color.Transparent, Corners)
                    .clickable { choose(if (star == rating) 0 else star) },
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    if (filled) "★" else "☆",
                    modifier = Modifier.offset(y = (-3).dp),
                    fontSize = 19.sp,
                    color = if (filled) Color(0xffffbf2f) else Muted,
                )
            }
        }
    }
}

@Composable
fun DetailActions(
    api: Api,
    item: Obj,
    isFile: Boolean,
    pos: Long,
    initial: Boolean,
    start: ((Long) -> Unit)?,
    trailer: (Int) -> Unit,
    menu: Boolean = false,
    seasonMenu: Boolean = false,
    playReport: ((Int, Int, Long) -> Unit)? = null,
    refresh: () -> Unit,
) {
    val context = api.context
    val id = item.int("id")!!
    val saved = item.str("in_watchlist") == "true"
    val watched = item.str("watched") == "true"
    val bulk = item.str("kind") in setOf("series", "season", "collection")
    val scope = rememberCoroutineScope()
    var pending by remember { mutableStateOf(false) }
    var preview by remember { mutableStateOf<Obj?>(null) }
    fun mutate(block: suspend () -> Unit) {
        if (pending) return
        pending = true
        scope.launch {
            try {
                block()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Toast.makeText(context, R.string.error, Toast.LENGTH_SHORT).show()
                refresh()
            } finally {
                pending = false
            }
        }
    }
    fun mark(token: String? = null) = mutate {
        if (bulk) {
            val result =
                api.call(
                        "items/$id/watch-state/bulk",
                        json(
                            "watched" to !watched,
                            "preview" to (token == null),
                            "revision_token" to token,
                        ),
                    )
                    .jsonObject
            if (token == null) {
                preview = result
                return@mutate
            }
        } else
            api.call(
                "items/$id/watch-state",
                json("watched" to !watched, "expected_revision" to item.int("state_revision")),
                "PUT",
            )
        refresh()
    }
    val watchLabel =
        tr(
            when {
                seasonMenu && watched -> R.string.season_unseen
                seasonMenu -> R.string.season_seen
                watched -> R.string.mark_unseen
                else -> R.string.mark_seen
            }
        )
    preview?.let { result ->
        AlertDialog(
            shape = Corners,
            onDismissRequest = { preview = null },
            title = { Text(watchLabel) },
            text = {
                val count = result.int("count") ?: 0
                Text(pluralStringResource(R.plurals.confirm_change, count, count))
            },
            dismissButton = {
                TextButton({ preview = null }, Modifier.initialFocus(), shape = Corners) {
                    Text(tr(R.string.cancel))
                }
            },
            confirmButton = {
                TextButton(
                    shape = Corners,
                    onClick = {
                        preview = null
                        mark(result.str("revision_token"))
                    },
                ) {
                    Text(tr(R.string.confirm))
                }
            },
        )
    }
    val actions: @Composable () -> Unit = {
        if (start != null) {
            CatalogueButton(
                tr(item.playLabel(pos > 0)) +
                    if (pos > 0 && !item.isContainer) "  " + clock(pos) else "",
                if (initial) Modifier.initialFocus() else Modifier,
                Glyph.Play,
                primary = true,
            ) {
                start(pos)
            }
            if (pos > 0)
                CatalogueButton(tr(R.string.restart), icon = Glyph.Restart, iconOnly = true) {
                    start(0)
                }
        } else if (!menu && (!item.isContainer || item.str("remote") == "true"))
            Text(tr(R.string.unavailable), color = Muted)
        if (!menu)
            item.obj("trailer")?.let { clip ->
                CatalogueButton(tr(R.string.trailer), icon = Glyph.Trailer, iconOnly = true) {
                    val file = clip.int("media_file_id")
                    if (file != null) trailer(file)
                    else {
                        val uri = clip.str("url").toUri()
                        try {
                            require(uri.scheme == "https")
                            context.startActivity(
                                Intent(Intent.ACTION_VIEW, uri)
                                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                            )
                        } catch (e: Exception) {
                            Toast.makeText(context, R.string.no_trailer_app, Toast.LENGTH_SHORT)
                                .show()
                        }
                    }
                }
            }
        item.watchlistPath(isFile)?.takeUnless { seasonMenu }?.let { path ->
            CatalogueButton(
                tr(if (saved) R.string.remove_title else R.string.save_title),
                icon = if (saved) Glyph.Minus else Glyph.Plus,
                iconOnly = !menu,
                active = saved,
            ) {
                mutate {
                    api.updateWatchlist(path, !saved, item.str("metadata_locale"))
                    refresh()
                }
            }
        }
        if (!isFile && item.str("remote") != "true")
            CatalogueButton(
                watchLabel,
                if (seasonMenu) Modifier.initialFocus() else Modifier,
                icon = Glyph.Seen,
                iconOnly = !menu,
                active = watched,
            ) {
                mark()
            }
        if (!seasonMenu && item.str("remote") != "true" && item.str("kind") != "collection") {
            val target = if (isFile) item.int("item_id") else id
            if (target != null)
                IssueButton(
                    api,
                    target,
                    if (isFile) id else item.int("playable_file_id"),
                    menu,
                    playReport,
                )
        }
        if (pending) CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
    }

    if (menu) Column(verticalArrangement = Arrangement.spacedBy(8.dp)) { actions() }
    else
        Row(
            Modifier.touchScroll(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(9.dp),
        ) {
            actions()
        }
}

@Composable
internal fun PosterMenu(api: Api, card: Obj, close: () -> Unit, details: () -> Unit) {
    var item by remember { mutableStateOf<Obj?>(null) }
    var failed by remember { mutableStateOf(false) }
    val route = card.destination()
    LaunchedEffect(route) {
        try {
            val parts = route.split("/")
            item =
                when (parts.first()) {
                    "item" -> api.get("items/${parts.last()}")
                    "file" -> api.get("media/${parts.last()}")
                    "remote" -> api.remoteTitle(parts[1], parts.last().toInt())
                    else -> null
                }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            failed = true
        }
    }
    androidx.compose.ui.window.Dialog(onDismissRequest = close) {
        Column(
            Modifier.remoteConfirm().width(330.dp).background(Panel, Corners).padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(card.str("title").ifBlank { card.str("file_name") }, fontSize = 19.sp)
            CatalogueButton(
                tr(R.string.details),
                Modifier.initialFocus(),
                Glyph.Info,
                onClick = details,
            )
            val selection = LocalSelection.current
            if (selection != null && route.startsWith("item/"))
                CatalogueButton(tr(R.string.select_titles), icon = Glyph.Check) {
                    selection.toggle(route.substringAfter('/').toInt())
                    close()
                }
            if (failed) Text(tr(R.string.error), color = Muted)
            else if (item == null && !route.startsWith("episode/")) LinearProgressIndicator()
            item?.let { d ->
                DetailActions(api, d, route.startsWith("file/"), 0L, false, null, {}, menu = true) {
                    api.catalogueRevision++
                    close()
                }
            }
        }
    }
}
