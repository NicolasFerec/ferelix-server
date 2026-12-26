package app.ferelix

import androidx.compose.animation.*
import androidx.compose.animation.core.tween
import androidx.compose.foundation.*
import androidx.compose.foundation.interaction.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.*
import androidx.compose.ui.draw.*
import androidx.compose.ui.focus.*
import androidx.compose.ui.graphics.*
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.*
import androidx.compose.ui.window.Popup
import androidx.compose.ui.window.PopupProperties
import coil3.compose.AsyncImage

@Composable
fun CatalogueButton(
    label: String,
    modifier: Modifier = Modifier,
    icon: Glyph? = null,
    iconOnly: Boolean = false,
    active: Boolean = false,
    primary: Boolean = false,
    tab: Boolean = false,
    onLongClick: (() -> Unit)? = null,
    onClick: () -> Unit,
) {
    val interaction = remember { MutableInteractionSource() }
    val focused by interaction.collectIsFocusedAsState()
    val hovered by interaction.collectIsHoveredAsState()
    val hot = focused || hovered
    val color =
        when {
            primary -> Blue
            hot -> Color.White.copy(.16f)
            tab -> Color.White.copy(if (active) .085f else 0f)
            else -> Panel
        }
    val tint =
        when {
            active && !tab -> Highlight
            tab && !hot && !active -> Muted
            else -> Color.White
        }
    val border =
        when {
            focused -> if (primary) Color.White else Highlight
            tab || primary -> Color.Transparent
            active -> Highlight.copy(.5f)
            else -> Color.White.copy(.13f)
        }
    Row(
        modifier
            .height(if (mobile()) 48.dp else if (tab) 35.dp else 39.dp)
            .clip(Corners)
            .background(color)
            .border(if (focused) 2.dp else 1.dp, border, Corners)
            .semantics {
                if (iconOnly) contentDescription = label
                if (tab) selected = active
            }
            .combinedClickable(
                onLongClick = onLongClick,
                interactionSource = interaction,
                indication = null,
                role = if (tab) Role.Tab else Role.Button,
                onClick = onClick,
            )
            .padding(horizontal = if (iconOnly) 10.dp else if (primary) 17.dp else 12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.Center,
    ) {
        if (icon != null) Symbol(icon, tint, 19.dp)
        @Composable
        fun Label() {
            Text(
                label,
                modifier = if (icon != null) Modifier.padding(start = 7.dp) else Modifier,
                color = tint,
                fontSize = 14.sp,
                fontWeight = if (primary) FontWeight.SemiBold else FontWeight.Medium,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        if (!iconOnly) Label()
        else if (!tab)
            AnimatedVisibility(
                visible = focused,
                modifier = Modifier.clearAndSetSemantics {},
                enter =
                    expandHorizontally(tween(150), expandFrom = Alignment.Start) +
                        fadeIn(tween(100)),
                exit =
                    shrinkHorizontally(tween(150), shrinkTowards = Alignment.Start) +
                        fadeOut(tween(90)),
            ) {
                Label()
            }
    }
}

@Composable
fun CatalogueHeader(
    libraries: List<Obj>,
    account: AccountMenu,
    active: String,
    initial: String = "",
    go: (String) -> Unit,
) {
    if (mobile()) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 16.dp).height(54.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Logo(Modifier.size(102.dp, 32.dp).clickable { go("home") })
            val library = libraries.firstOrNull { libraryRoute(it) == active }
            Text(
                library?.str("name").orEmpty(),
                Modifier.weight(1f).padding(horizontal = 16.dp),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                color = Muted,
            )
            AccountButton(account)
        }
        return
    }
    val tabs =
        listOf("home" to tr(R.string.home), "watchlist" to tr(R.string.watchlist)) +
            libraries.map { libraryRoute(it) to it.str("name") }
    Row(
        Modifier.fillMaxWidth().height(64.dp).padding(horizontal = 32.dp).focusGroup(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Logo()
        LazyRow(
            Modifier.weight(1f).focusGroup(),
            horizontalArrangement = Arrangement.spacedBy(4.dp),
            state =
                rememberLazyListState(
                    tabs.indexOfFirst { it.first == initial.ifEmpty { active } }.coerceAtLeast(0)
                ),
        ) {
            items(tabs, key = { it.first }) { (route, label) ->
                CatalogueButton(
                    label,
                    (if (initial == route) Modifier.initialFocus() else Modifier).widthIn(
                        max = 180.dp
                    ),
                    tab = true,
                    active = active == route,
                ) {
                    go(route)
                }
            }
        }
        CatalogueButton(
            tr(R.string.search),
            if (initial == "search") Modifier.initialFocus() else Modifier,
            Glyph.Search,
            iconOnly = true,
            active = active == "search",
            tab = true,
        ) {
            go("search")
        }
        AccountButton(account)
    }
    HorizontalDivider(color = Color.White.copy(.06f))
}

data class AccountMenu(
    val username: String,
    val avatar: String?,
    val settings: () -> Unit,
    val logout: () -> Unit,
    val profile: (() -> Unit)? = null,
    val switchAccount: (() -> Unit)? = null,
    val devices: (() -> Unit)? = null,
)

@Composable
fun AccountButton(account: AccountMenu) {
    var expanded by remember { mutableStateOf(false) }
    var focused by remember { mutableStateOf(false) }
    val label = tr(R.string.account_menu)
    Box {
        Box(
            Modifier.size(40.dp)
                .clip(CircleShape)
                .background(Panel)
                .border(
                    if (focused) 2.dp else 1.dp,
                    if (focused || expanded) Highlight else Color.White.copy(.15f),
                    CircleShape,
                )
                .semantics { contentDescription = label }
                .onFocusChanged { focused = it.isFocused }
                .clickable(role = Role.Button) { expanded = true },
            contentAlignment = Alignment.Center,
        ) {
            Text(
                account.username.take(2).uppercase().ifEmpty { "…" },
                color = Color.White,
                fontSize = 14.sp,
                fontWeight = FontWeight.SemiBold,
            )
            if (account.avatar != null)
                AsyncImage(
                    account.avatar,
                    null,
                    Modifier.fillMaxSize().padding(2.dp).clip(CircleShape),
                    contentScale = ContentScale.Crop,
                )
        }
        if (expanded)
            Popup(
                alignment = Alignment.TopEnd,
                offset = IntOffset(0, with(LocalDensity.current) { 52.dp.roundToPx() }),
                onDismissRequest = { expanded = false },
                properties = PopupProperties(focusable = true),
            ) {
                Column(
                    Modifier.width(224.dp)
                        .background(Panel, Corners)
                        .border(1.dp, Color.White.copy(.12f), Corners)
                        .padding(8.dp)
                ) {
                    if (account.username.isNotBlank()) {
                        Text(
                            account.username,
                            Modifier.padding(12.dp),
                            fontWeight = FontWeight.SemiBold,
                            fontSize = 14.sp,
                            color = Color.White,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        HorizontalDivider(color = Color.White.copy(.12f))
                        Spacer(Modifier.height(4.dp))
                    }
                    for ((id, action) in
                        listOfNotNull(
                            account.profile?.let { R.string.profile to it },
                            account.switchAccount?.let { R.string.switch_account to it },
                            R.string.settings to account.settings,
                            account.devices?.let { R.string.devices to it },
                            R.string.logout to account.logout,
                        )) {
                        var hot by remember { mutableStateOf(false) }
                        Text(
                            tr(id),
                            (if (
                                    id ==
                                        (if (account.profile != null) R.string.profile
                                        else R.string.settings)
                                )
                                    Modifier.initialFocus()
                                else Modifier)
                                .fillMaxWidth()
                                .clip(Corners)
                                .background(if (hot) Color.White.copy(.12f) else Color.Transparent)
                                .onFocusChanged { hot = it.isFocused }
                                .clickable(role = Role.Button) {
                                    expanded = false
                                    action()
                                }
                                .padding(12.dp),
                            color = Color.White,
                            fontSize = 14.sp,
                        )
                    }
                }
            }
    }
}
