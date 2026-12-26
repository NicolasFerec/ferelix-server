package app.ferelix

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.lazy.grid.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.*
import androidx.compose.ui.draw.*
import androidx.compose.ui.focus.*
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.*
import androidx.lifecycle.viewmodel.compose.viewModel
import coil3.compose.AsyncImage
import kotlinx.coroutines.*

private val Obj.title
    get() = str("title").ifBlank { str("file_name") }
private val Obj.identity
    get() = destination()
private val Obj.poster
    get() = str("poster_url").ifBlank { str("thumbnail_url") }

internal fun Obj.detailSeriesPoster(): String? =
    if (str("kind") == "episode") obj("series_preview")?.poster?.takeIf { it.isNotBlank() }
    else null

data class PosterInfo(val title: String, val url: String, val landscape: Boolean)

internal fun Obj.posterInfo(home: Boolean = false): PosterInfo {
    val episode = str("kind") == "episode"
    val series = if (episode || str("item_kind") == "episode") obj("series_preview") else null
    if (series != null && series.title.isNotBlank())
        return PosterInfo(series.title, series.poster, false)
    return PosterInfo(title, poster, episode && !home)
}

@Composable
private fun BoxScope.PosterProgress(item: Obj) {
    val fraction = (item.num("progress_percent") / 100).toFloat().coerceIn(0f, 1f)
    if (fraction <= 0f) return
    Box(
        Modifier.align(Alignment.BottomStart)
            .fillMaxWidth()
            .height(6.dp)
            .background(Color.Black.copy(alpha = .6f))
    ) {
        Box(
            Modifier.widthIn(min = 2.dp)
                .fillMaxWidth(fraction)
                .fillMaxHeight()
                .background(Color(0xff0055d6))
        )
    }
}

@Composable
internal fun Poster(
    api: Api,
    item: Obj,
    modifier: Modifier = Modifier,
    info: PosterInfo = item.posterInfo(),
    context: PosterContext = PosterContext.Catalogue,
    selectOnly: Boolean = false,
    gridEntry: GridEntry? = null,
    cardWidth: Dp = ShelfLayout.Regular.width(info),
    open: (Obj) -> Unit,
) {
    var focus by remember { mutableStateOf(false) }
    val selection = LocalSelection.current
    val destination = item.destination()
    val selectionId =
        if (!selectOnly && destination.startsWith("item/")) item.int("item_id") ?: item.int("id")
        else null
    val selecting = selectionId != null && selection != null && selection.ids.isNotEmpty()
    var menu by remember(destination) { mutableStateOf(false) }
    if (menu)
        PosterMenu(api, item, { menu = false }) {
            menu = false
            open(item)
        }
    Column(
        modifier
            .onFocusChanged { focus = it.isFocused }
            .graphicsLayer {
                scaleX = if (focus) 1.035f else 1f
                scaleY = scaleX
            }
            .combinedClickable(
                interactionSource = null,
                indication = null,
                onLongClick =
                    if (selectOnly) null
                    else
                        ({
                            if (selecting) selection.showActions = true else menu = true
                        }),
                onClick = {
                    if (selecting) selection.toggle(selectionId) else open(item)
                },
            )
            .padding(3.dp)
    ) {
        Box(
            Modifier.fillMaxWidth()
                .aspectRatio(info.aspect)
                .drawWithContent {
                    drawContent()
                    if (focus) {
                        val inset = 1.dp.toPx()
                        drawRoundRect(
                            Highlight,
                            androidx.compose.ui.geometry.Offset(inset, inset),
                            androidx.compose.ui.geometry.Size(
                                size.width - 2 * inset,
                                size.height - 2 * inset,
                            ),
                            CornerRadius(5.dp.toPx()),
                            style = Stroke(2 * inset),
                        )
                    }
                }
                .clip(Corners)
                .then(if (gridEntry == null) Modifier.background(Panel) else Modifier)
        ) {
            if (gridEntry != null) GridImage(gridEntry)
            else {
                Text(
                    info.title,
                    Modifier.padding(10.dp),
                    fontSize = 14.sp,
                    maxLines = 4,
                    color = Muted,
                )
                AsyncImage(
                    api.art(item.cardPath(info, LocalDensity.current.artworkWidth(cardWidth))),
                    null,
                    Modifier.fillMaxSize(),
                    contentScale = ContentScale.Crop,
                )
            }
            val missing = item.str("availability") == "missing"
            if (missing)
                Text(
                    tr(R.string.unavailable).uppercase(),
                    Modifier.align(Alignment.TopCenter)
                        .fillMaxWidth()
                        .background(Color.Black.copy(alpha = .75f))
                        .padding(8.dp),
                    color = Color(0xffffb86a),
                    textAlign = TextAlign.Center,
                    fontWeight = FontWeight.SemiBold,
                    fontSize = 12.sp,
                    lineHeight = 16.sp,
                    letterSpacing = .05.em,
                )
            if (!missing) StatusRibbon(item)
            if (selecting && selectionId in selection.ids)
                Box(Modifier.align(Alignment.TopStart).background(Blue, Corners).padding(4.dp)) {
                    Symbol(Glyph.Check, Color.White)
                }
            if (item.str("watched") == "true")
                Text(
                    "✓",
                    Modifier.align(Alignment.TopEnd)
                        .padding(top = if (missing) 36.dp else 0.dp)
                        .background(Blue)
                        .padding(horizontal = 6.dp),
                )
            PosterProgress(item)
        }
        val gridTitle =
            if (gridEntry != null && item.str("kind").ifBlank { item.str("item_kind") } != "episode")
                info.title
            else null
        if (gridTitle == null) {
            Text(
                info.title,
                Modifier.padding(top = 12.dp),
                fontSize = 14.sp,
                lineHeight = 20.sp,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                color = Color.White,
            )
        }
        PosterDetails(item, context, gridTitle)
    }
}

@Composable
fun Shelf(
    api: Api,
    title: String,
    items: List<Obj>,
    focusFirst: Boolean = false,
    restore: Boolean = true,
    browse: Obj? = null,
    context: PosterContext = PosterContext.Catalogue,
    selectOnly: Boolean = false,
    home: Boolean = false,
    open: (Obj) -> Unit,
) {
    val layout = shelfLayout()
    if (title.isNotEmpty()) {
        val link = if (browse == null) Modifier else Modifier.clickable { open(browse) }
        Text(
            title + if (browse != null) "  ›" else "",
            Modifier.padding(start = layout.headingStart).then(link),
            fontWeight = FontWeight.Bold,
            fontSize = 18.sp,
        )
    }
    var selected by rememberSaveable { mutableStateOf("") }
    val row = rememberLazyListState()
    val active = remember { mutableStateOf(false) }
    ShelfPrefetch(api, items, row, active, layout, home)
    CatalogueRow(
        Modifier.fillMaxWidth()
            .onFocusChanged { active.value = it.hasFocus }
            .focusRestorer()
            .focusGroup(),
        state = row,
        horizontalArrangement = shelfSpacing,
        contentPadding = layout.padding,
    ) {
        items(items, key = { it.identity }) { card ->
            val info = card.posterInfo(home)
            val width = layout.width(info)
            var mod = Modifier.width(width)
            if (
                restore &&
                    (selected == card.identity ||
                        ((focusFirst || selected.isNotEmpty()) &&
                            card == items.first() &&
                            items.none { it.identity == selected }))
            )
                mod = mod.initialFocus()
            Poster(api, card, mod, info, context, selectOnly, cardWidth = width) {
                selected = it.identity
                open(it)
            }
        }
    }
}

@Composable
fun Home(api: Api, account: AccountMenu, go: (String) -> Unit, open: (Obj) -> Unit) {
    val model: HomeModel = viewModel()
    val (libraries, shelves, error, loaded) = model.state.collectAsState().value
    var retry by remember { mutableIntStateOf(0) }
    var last by rememberSaveable { mutableStateOf("home") }
    val state = rememberLazyListState()
    LaunchedEffect(retry, api.catalogueRevision) {
        model.refresh(api)
        if (last.startsWith("row:") || last in setOf("resume", "next", "recent")) {
            if (model.state.value.shelves.none { it.key == last }) last = "home"
        }
    }
    CatalogueLayout("home", go) {
        CatalogueHeader(libraries, account, "home", last) {
            last = it
            if (it == "home") retry++ else go(it)
        }
        TvNotices(api)
        when {
            error && !loaded -> Failure { retry++ }
            !loaded -> CatalogueSkeleton()
            shelves.isEmpty() -> Text(tr(R.string.empty), Modifier.padding(36.dp), color = Muted)
            else ->
                LazyColumn(
                    Modifier.fillMaxSize().revealTopOnFocus(state),
                    state = state,
                    contentPadding = homePadding,
                    verticalArrangement = shelfRowSpacing,
                ) {
                    items(shelves, key = { it.key }) { row ->
                        Shelf(
                            api,
                            row.name,
                            row.cards,
                            restore = last == row.key,
                            home = true,
                            browse =
                                row.browse?.let { rowLink ->
                                    val library = libraries.firstOrNull {
                                        it.int("id") == rowLink.int("library_id")
                                    }
                                    Obj(
                                        rowLink +
                                            json(
                                                "library_kind" to
                                                    if (library?.str("library_type") == "movie")
                                                        "movie"
                                                    else "series"
                                            )
                                    )
                                },
                            context =
                                if (row.key == "resume") PosterContext.Resume
                                else PosterContext.Catalogue,
                        ) {
                            last = row.key
                            open(it)
                        }
                    }
                }
        }
    }
}

private suspend fun Api.detailRows(filter: String, limit: Int): List<Obj> {
    val result = mutableListOf<Obj>()
    while (result.size < limit) {
        val page = rows("items?$filter&skip=${result.size}&limit=48")
        result += page
        if (page.size < 48) break
    }
    return result
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
fun Detail(
    api: Api,
    id: Int,
    isFile: Boolean,
    open: (Obj) -> Unit,
    back: () -> Unit,
    initialSeason: Int? = null,
    remoteKind: String? = null,
    remoteNumber: Int? = null,
    previewKind: String? = null,
    play: (Int, Int, Long, Int, Int) -> Unit,
) {
    var item by remember { mutableStateOf<Obj?>(null) }
    var file by remember { mutableStateOf<Obj?>(null) }
    var continuation by remember { mutableStateOf<Obj?>(null) }
    var error by remember { mutableStateOf(false) }
    var retry by remember { mutableIntStateOf(0) }
    var audio by rememberSaveable { mutableIntStateOf(-2) }
    var sub by rememberSaveable { mutableIntStateOf(-2) }
    var season by rememberSaveable { mutableStateOf(initialSeason) }
    var seasonMenu by remember(id) { mutableStateOf<Obj?>(null) }
    var seasons by remember { mutableStateOf(listOf<Obj>()) }
    var seasonLimit by rememberSaveable { mutableIntStateOf(48) }
    var related by remember { mutableStateOf(listOf<Obj>()) }
    var childSelected by rememberSaveable { mutableStateOf(false) }
    val state = rememberScrollState()
    val tabsFocus = remember { FocusRequester() }
    var optionsFile by rememberSaveable { mutableStateOf<Int?>(null) }
    LaunchedEffect(retry, seasonLimit, api.catalogueRevision) {
        error = false
        try {
            val detail =
                when {
                    remoteKind != null -> api.remoteTitle(remoteKind, id)
                    remoteNumber != null -> api.get("items/$id/episodes/$remoteNumber")
                    isFile -> api.get("media/$id")
                    else -> api.get("items/$id")
                }
            val type = detail.str("kind")
            val (next, media, loaded) =
                coroutineScope {
                    val seasonRequest =
                        if (
                            remoteKind == null &&
                                type == "series" &&
                                detail.str("episode_layout") != "direct"
                        )
                            async { api.detailRows("parent_id=$id&kind=season", seasonLimit) }
                        else null
                    val next =
                        if (remoteKind == null && detail.isContainer)
                            api.get("items/$id/continuation?mode=continue")
                        else null
                    val target = detail.playbackTarget(next, isFile)
                    val media =
                        if (isFile) detail else target?.let { api.get("media/${it.fileId}") }
                    Triple(next, media, seasonRequest?.await())
                }
            val choice = detail.playbackTarget(next, isFile)
            if (loaded != null) {
                val preferred = season ?: next?.obj("item")?.int("parent_id")
                val extra =
                    if (
                        preferred != null &&
                            preferred != id &&
                            loaded.none { it.int("id") == preferred }
                    ) {
                        try {
                            api.get("items/$preferred").takeIf {
                                it.str("kind") == "season" && it.int("parent_id") == id
                            }
                        } catch (e: CancellationException) {
                            throw e
                        } catch (_: Exception) {
                            null
                        }
                    } else null
                seasons = loaded + listOfNotNull(extra)
            }
            if (optionsFile != choice?.fileId) {
                audio = -2
                sub = -2
                optionsFile = choice?.fileId
            }
            file = media
            continuation = next
            item = detail
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            error = true
        }
    }
    if (error) {
        Failure { retry++ }
        return
    }
    val d =
        item
            ?: return DetailSkeleton(
                if (remoteNumber != null) "episode" else remoteKind ?: previewKind,
                back,
            )
    val f = file
    val playback = d.playbackTarget(continuation, isFile)
    val pos = playback?.positionMs ?: 0L
    val container = d.isContainer && remoteKind == null
    val isCollection = d.str("kind") == "collection"
    val collection = d.list("collections").firstOrNull()
    LaunchedEffect(collection, api.catalogueRevision) {
        if (collection != null && d.str("kind") == "movie") {
            try {
                related = api.rows("items?collection_id=${collection.int("id")}&limit=24")
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                related = emptyList()
            }
        }
    }
    val cast = remember(d) { d.cast() }
    val scope = rememberCoroutineScope()
    var ratingPending by remember { mutableStateOf(false) }
    fun rate(stars: Int) {
        if (ratingPending) return
        ratingPending = true
        scope.launch {
            try {
                val result = api.call(d.ratingPath(), ratingPayload(stars), "PUT") as Obj
                item = Obj((item ?: d) + ("my_rating" to result.getValue("stars")))
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                android.widget.Toast.makeText(
                        api.context,
                        R.string.error,
                        android.widget.Toast.LENGTH_SHORT,
                    )
                    .show()
            } finally {
                ratingPending = false
            }
        }
    }
    val seriesPoster = d.detailSeriesPoster()
    seasonMenu?.let { target ->
        androidx.compose.ui.window.Dialog(onDismissRequest = { seasonMenu = null }) {
            Column(
                Modifier.remoteConfirm().width(330.dp).background(Panel, Corners)
                    .verticalScroll(rememberScrollState()).padding(20.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Text(target.title, fontSize = 19.sp, fontWeight = FontWeight.Bold)
                DetailActions(
                    api,
                    target,
                    false,
                    0L,
                    false,
                    null,
                    {},
                    menu = true,
                    seasonMenu = true,
                ) {
                    seasonMenu = null
                    retry++
                }
            }
        }
    }
    val selectedSeason = d.seasonFor(seasons, season, continuation?.obj("item"))
    val start: ((Long) -> Unit)? = playback?.let { choice ->
        { at ->
            childSelected = false
            play(if (isFile) 0 else choice.item.int("id")!!, choice.fileId, at, audio, sub)
        }
    }
    Column(
        Modifier.fillMaxSize().verticalScroll(state).padding(bottom = 32.dp),
        verticalArrangement = Arrangement.spacedBy(9.dp),
    ) {
        DetailIntro(
            api.art(d.str("backdrop_url")),
            d.str("kind") == "episode" && seriesPoster == null,
            if (f == null && !childSelected) Modifier.initialFocus() else Modifier,
            back,
            { modifier ->
                Box(modifier) {
                    AsyncImage(
                        api.art(seriesPoster ?: d.poster),
                        null,
                        Modifier.fillMaxSize(),
                        contentScale = ContentScale.Crop,
                    )
                    StatusRibbon(d)
                    if (d.str("watched") == "true")
                        Box(
                            Modifier.align(Alignment.TopEnd)
                                .padding(7.dp)
                                .background(Blue, Corners)
                                .padding(3.dp)
                        ) {
                            Symbol(Glyph.Check, Color.White)
                        }
                    PosterProgress(d)
                }
            },
        ) {
            DetailHeading(d, f, isFile, ::rate, open)
            DetailActions(
                api,
                d,
                isFile,
                pos,
                !childSelected,
                start,
                { play(0, it, 0, -2, -2) },
                playReport = { target, media, position -> play(target, media, position, -2, -2) },
            ) {
                retry++
            }
            if (d.str("tagline").isNotBlank())
                Text(
                    d.str("tagline"),
                    fontSize = 15.sp,
                    fontStyle = androidx.compose.ui.text.font.FontStyle.Italic,
                    color = Color(0xffd1d5db),
                )
            if (d.str("overview").isNotBlank())
                Text(
                    d.str("overview"),
                    Modifier.widthIn(max = 768.dp),
                    color = Color(0xffd1d5db),
                    fontSize = 14.sp,
                    lineHeight = 28.sp,
                )
            if (container)
                ContainerOptions(
                    continuation,
                    playback,
                    f,
                    audio,
                    sub,
                    { audio = it },
                    { sub = it },
                    tabsFocus.takeIf { seasons.isNotEmpty() },
                    open,
                )
            else if (f != null) TrackButtons(f, audio, sub, { audio = it }, { sub = it })
            d.int("series_id")
                ?.takeIf { it != id && d.str("kind") != "episode" }
                ?.let { series ->
                    CatalogueButton(tr(R.string.series_link), tab = true) {
                        open(json("item_id" to series))
                    }
                }
        }
        if (container)
            Column(
                Modifier.padding(horizontal = 34.dp),
                verticalArrangement = Arrangement.spacedBy(18.dp),
            ) {
                Text(
                    tr(if (isCollection) R.string.collection_titles else R.string.episode),
                    fontWeight = FontWeight.Bold,
                    fontSize = 18.sp,
                )
                if (seasons.isNotEmpty())
                    CatalogueRow(
                        Modifier.fillMaxWidth()
                            .focusRequester(tabsFocus)
                            .focusRestorer()
                            .focusGroup(),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        val tabs =
                            seasons.map { it.int("id")!! to it.title } +
                                if (d.str("episode_layout") == "mixed")
                                    listOf(id to api.context.getString(R.string.direct_episodes))
                                else emptyList()
                        items(tabs) { (value, label) ->
                            val target = seasons.firstOrNull { it.int("id") == value && it.str("remote") != "true" }
                            CatalogueButton(
                                label,
                                Modifier,
                                tab = true,
                                active = selectedSeason == value,
                                onLongClick = target?.let { { seasonMenu = it } },
                            ) {
                                if (selectedSeason != value) {
                                    season = value
                                    childSelected = false
                                }
                            }
                        }
                        if (seasons.size >= seasonLimit)
                            item {
                                CatalogueButton(tr(R.string.more)) { seasonLimit += 48 }
                            }
                    }
            }
        if (container && selectedSeason != null)
            key(selectedSeason) {
                ContainerGrid(
                    api,
                    selectedSeason,
                    isCollection,
                    retry,
                    tabsFocus.takeIf { seasons.isNotEmpty() },
                    childSelected,
                ) {
                    childSelected = true
                    open(it)
                }
            }
        if (cast.isNotEmpty()) CastRow(api, cast, open)
        if (related.isNotEmpty() && collection != null)
            Column {
                var titleFocused by remember { mutableStateOf(false) }
                val tint = if (titleFocused) Highlight else Color.White
                Row(
                    Modifier.padding(start = 26.dp)
                        .onFocusChanged { titleFocused = it.isFocused }
                        .border(
                            2.dp,
                            if (titleFocused) Highlight else Color.Transparent,
                            Corners,
                        )
                        .clip(Corners)
                        .clickable { open(json("item_id" to collection.int("id"))) }
                        .padding(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        collection.title,
                        color = tint,
                        fontSize = 20.sp,
                        fontWeight = FontWeight.SemiBold,
                    )
                    Symbol(Glyph.Right, tint, 16.dp)
                }
                Shelf(api, "", related, restore = childSelected) {
                    if (it.int("id") != d.int("id")) {
                        childSelected = true
                        open(it)
                    }
                }
            }
    }
}

@Composable
internal fun DetailIntro(
    backdrop: String?,
    landscape: Boolean,
    backModifier: Modifier,
    back: () -> Unit,
    poster: @Composable (Modifier) -> Unit,
    content: @Composable ColumnScope.() -> Unit,
) {
    Box(Modifier.fillMaxWidth()) {
        if (!backdrop.isNullOrBlank())
            AsyncImage(
                backdrop,
                null,
                Modifier.matchParentSize().alpha(.2f),
                alignment = Alignment.TopCenter,
                contentScale = ContentScale.Crop,
            )
        Box(
            Modifier.matchParentSize()
                .background(
                    Brush.verticalGradient(listOf(Color.Transparent, Night.copy(.6f), Night))
                )
        )
        Column(
            Modifier.fillMaxWidth().padding(top = 5.dp, bottom = 22.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Box(Modifier.padding(start = 24.dp)) {
                CatalogueButton(
                    tr(R.string.back),
                    backModifier,
                    icon = Glyph.Arrow,
                    tab = true,
                    onClick = back,
                )
            }
            if (narrow()) {
                Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp),
                    verticalArrangement = Arrangement.spacedBy(14.dp)) {
                    poster(Modifier.align(Alignment.CenterHorizontally)
                        .width(if (landscape) 240.dp else 132.dp)
                        .aspectRatio(if (landscape) StillAspect else PosterAspect)
                        .clip(Corners).background(Panel))
                    content()
                }
            } else Row(
                Modifier.padding(horizontal = 34.dp),
                horizontalArrangement = Arrangement.spacedBy(32.dp),
            ) {
                poster(
                    Modifier.width(186.dp)
                        .aspectRatio(if (landscape) StillAspect else PosterAspect)
                        .clip(Corners)
                        .background(Panel)
                )
                Column(
                    Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(16.dp),
                    content = content,
                )
            }
        }
    }
}

@Composable
fun TrackButtons(
    file: Obj,
    audio: Int,
    sub: Int,
    pickAudio: (Int) -> Unit,
    pickSub: (Int) -> Unit,
    compact: Boolean = false,
    modifier: Modifier = Modifier,
    nextFocus: FocusRequester? = null,
    onMenuHeight: (Int) -> Unit = {},
) {
    @Composable
    fun Options(buttonModifier: Modifier = Modifier) {
        if (!compact)
            TrackLine(Glyph.VideoTrack, tr(R.string.info_video)) {
                TrackField(
                    file.track("video")?.videoLabel().orEmpty().ifBlank { tr(R.string.track_unknown) },
                    technologies = file.track("video")?.technologies().orEmpty(),
                )
            }
        val locale = androidx.compose.ui.platform.LocalConfiguration.current.locales[0]
        val unknown = tr(R.string.track_unknown)
        val forced = tr(R.string.track_forced)
        val full = tr(R.string.track_full)
        val commentary = tr(R.string.track_commentary)
        for (kind in listOf("audio", "subtitle")) {
            val tracks = file.list("${kind}_tracks")
            if (tracks.isEmpty() && compact) continue
            val isAudio = kind == "audio"
            val resources = androidx.compose.ui.platform.LocalResources.current
            val ids =
                remember(tracks, locale, kind) {
                    tracks.map {
                        it.index to
                            if (isAudio)
                                it.audioLabel(locale).ifBlank {
                                    resources.getString(R.string.track_audio_number, it.index)
                                }
                            else it.subtitleLabel(locale, unknown, forced, full, commentary)
                    }
                }
            if (!compact && isAudio && ids.isEmpty()) {
                TrackLine(Glyph.AudioTrack, tr(R.string.audio)) { TrackField(unknown) }
                continue
            }
            val choices = if (isAudio) ids else listOf(-1 to tr(R.string.off)) + ids
            val selected =
                when (val value = if (isAudio) audio else sub) {
                    -2 ->
                        file.int("default_${kind}_stream_index")
                            ?: (if (isAudio) file.track("audio")?.index else null)
                            ?: choices.first().first
                    else -> value
                }
            val label =
                remember(choices, selected, compact, locale, tracks) {
                    val summary =
                        if (compact && isAudio)
                            file.track("audio", selected)?.audioLabel(locale, compact = true)
                        else null
                    summary?.takeIf { it.isNotBlank() }
                        ?: choices.firstOrNull { it.first == selected }?.second
                } ?: if (isAudio) unknown else tr(R.string.off)
            val icon = if (isAudio) Glyph.Audio else Glyph.Captions
            @Composable
            fun Menu() {
                ChoiceMenu(
                    label,
                    icon,
                    choices,
                    selected,
                    if (compact) buttonModifier
                    else
                        Modifier.focusProperties {
                            if (
                                nextFocus != null &&
                                    (!isAudio || file.list("subtitle_tracks").isEmpty())
                            )
                                down = nextFocus
                        },
                    onMenuHeight,
                    flags = remember(tracks) { tracks.associate { it.index to it.flagRegion() } },
                    technologies = remember(tracks) { tracks.associate { it.index to it.technologies() } },
                    languageTracks = remember(tracks, isAudio) {
                        if (isAudio) tracks.filter { it.audioLanguage().isNotBlank() }.map { it.index }.toSet()
                        else emptySet()
                    },
                    field = !compact,
                    choose = if (isAudio) pickAudio else pickSub,
                )
            }
            if (compact) Menu()
            else
                TrackLine(
                    if (isAudio) Glyph.AudioTrack else Glyph.SubtitleTrack,
                    tr(if (isAudio) R.string.audio else R.string.subtitles),
                ) {
                    Menu()
                }
        }
    }
    if (compact)
        Row(modifier, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            Options(Modifier.weight(1f, fill = false))
        }
    else
        Column(Modifier.widthIn(max = 672.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Options()
        }
}
