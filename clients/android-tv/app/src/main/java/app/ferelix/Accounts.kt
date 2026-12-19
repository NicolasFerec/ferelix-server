package app.ferelix

import android.content.Context
import android.os.Build
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.*
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.input.key.*
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.*
import androidx.compose.ui.window.Dialog
import coil3.compose.AsyncImage
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle
import java.util.UUID
import kotlinx.coroutines.*
import kotlinx.serialization.json.jsonObject

internal fun installationId(context: Context): String {
    val prefs = Options(context).prefs
    return prefs.getString("installation", null)
        ?: UUID.randomUUID().toString().also { prefs.edit().putString("installation", it).apply() }
}

internal const val MAX_ACCOUNTS = 5

internal fun accountPosition(ids: List<Int?>, positions: List<Int>, id: Int): Int {
    val index = ids.indexOf(id)
    if (index >= 0) return positions[index]
    check(ids.size < MAX_ACCOUNTS)
    return (positions.maxOrNull() ?: -1) + 1
}

private const val DISPLAY_ORDER = "account_display_order"

internal fun <T> orderedAccounts(items: List<T>, order: String?, id: (T) -> String): List<T> {
    val positions = order?.split(",") ?: return items
    return items.sortedBy {
        positions.indexOf(id(it)).takeIf { index -> index >= 0 } ?: Int.MAX_VALUE
    }
}

internal fun startupAccount(ids: List<String>, last: String?, automatic: Boolean) =
    ids.singleOrNull() ?: last?.takeIf { automatic && it in ids }

@Composable
fun AutoLogin(prefs: Options) {
    var enabled by remember { mutableStateOf(prefs.prefs.getBoolean("automatic", false)) }
    Preference(tr(R.string.auto_login), enabled = enabled) {
        enabled = !enabled
        prefs.set("automatic", enabled)
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
fun Accounts(context: Context) {
    val prefs = remember { Options(context) }
    val users = remember { mutableStateListOf<Api>() }
    val scope = rememberCoroutineScope()
    var loaded by remember { mutableStateOf(false) }
    var active by remember { mutableStateOf<Api?>(null) }
    var adding by remember { mutableStateOf(false) }
    var previous by remember { mutableStateOf<Api?>(null) }
    fun select(api: Api?) {
        active = api
        adding = false
        if (api != null) prefs.prefs.edit().putString("last", api.sessionId).apply()
    }
    fun saveOrder() {
        prefs.prefs
            .edit()
            .putString(DISPLAY_ORDER, users.joinToString(",") { it.sessionId })
            .apply()
    }
    fun removed(api: Api) {
        users.remove(api)
        saveOrder()
        if (previous == api) previous = null
        if (active == api || (active == null && previous == null && !adding && api.expired))
            select(users.singleOrNull())
    }
    LaunchedEffect(Unit) {
        users.addAll(
            orderedAccounts(Api.restoreAll(context), prefs.prefs.getString(DISPLAY_ORDER, null)) {
                it.sessionId
            }
        )
        val id =
            startupAccount(
                users.map { it.sessionId },
                prefs.prefs.getString("last", null),
                prefs.prefs.getBoolean("automatic", false),
            )
        select(users.find { it.sessionId == id })
        loaded = true
    }
    for (user in users) key(user.sessionId) {
        LaunchedEffect(user.expired) {
            if (user.expired) removed(user)
            else
                try {
                    user.ensureAccess()
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    /* retry on next request */
                }
        }
    }
    val current = active
    when {
        !loaded -> Busy()
        adding || users.isEmpty() ->
            Connect(users.firstOrNull()?.server, { adding = false }) { api ->
                val old = users.find { it.identity?.int("id") == api.identity?.int("id") }
                if (old != null) {
                    previous = null
                    users[users.indexOf(old)] = api
                    scope.launch { if (!old.logout()) old.forgetLocal() }
                } else users.add(api)
                saveOrder()
                select(api)
            }
        current != null ->
            key(current.sessionId) {
                CompositionLocalProvider(
                    androidx.compose.foundation.gestures.LocalBringIntoViewSpec provides
                        RemoteScroll
                ) {
                    Catalogue(
                        current,
                        {
                            previous = current
                            active = null
                        },
                    ) {
                        removed(current)
                    }
                }
            }
        else -> {
            BackHandler(previous != null) { select(previous) }
            AccountPicker(
                users,
                prefs,
                ::select,
                ::removed,
                move = { user, destination ->
                    if (user in users && destination in users.indices) {
                        users.remove(user)
                        users.add(destination, user)
                        saveOrder()
                    }
                },
            ) {
                adding = true
            }
        }
    }
}

@Composable
private fun AccountPicker(
    users: List<Api>,
    prefs: Options,
    select: (Api) -> Unit,
    removed: (Api) -> Unit,
    move: (Api, Int) -> Unit,
    add: () -> Unit,
) {
    var target by remember { mutableStateOf<Api?>(null) }
    var moving by remember(users.map { it.sessionId }) { mutableStateOf<Api?>(null) }
    var position by remember { mutableIntStateOf(0) }
    val active = moving
    val preview = if (active == null) users else users.toMutableList().apply {
        remove(active)
        add(position, active)
    }
    BackHandler(active != null) { moving = null }
    target
        ?.takeIf { it in users }
        ?.let { user ->
            ProfileActions(
                user,
                users.size,
                { target = null },
                {
                    position = users.indexOf(user)
                    moving = user
                    target = null
                },
                { removed(user) },
            )
        }
    var linkFocused by remember { mutableStateOf(false) }
    val last = prefs.prefs.getString("last", null)
    val focus = users.find { it.sessionId == last } ?: users.firstOrNull()
    LaunchedEffect(Unit) {
        for (user in users.toList()) launch {
            try {
                user.get("users/me/identity")
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {}
        }
    }
    Column(
        Modifier.fillMaxSize()
            .onPreviewKeyEvent { event ->
                if (active == null) return@onPreviewKeyEvent false
                val delta = when (event.key) {
                    Key.DirectionLeft -> -1
                    Key.DirectionRight -> 1
                    Key.DirectionDown, Key.DirectionUp -> 0
                    else -> return@onPreviewKeyEvent false
                }
                if (event.type == KeyEventType.KeyDown)
                    position = (position + delta).coerceIn(users.indices)
                true
            }
            .background(Brush.verticalGradient(listOf(Color(0xff101b31), Night, Night)))
            .padding(horizontal = 44.dp, vertical = 34.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Logo(Modifier.size(112.dp, 36.dp))
        Column(
            Modifier.weight(1f),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center,
        ) {
            Text(tr(if (active == null) R.string.who else R.string.move_hint), fontSize = 30.sp, fontWeight = FontWeight.SemiBold)
            Spacer(Modifier.height(28.dp))
            LazyRow(
                horizontalArrangement = Arrangement.spacedBy(20.dp),
                contentPadding = PaddingValues(8.dp),
            ) {
                items(preview, key = { it.sessionId }) { user ->
                    val highlighted = user == active
                    val identity = user.identity
                    var focused by remember { mutableStateOf(false) }
                    Column(
                        (if (user == focus) Modifier.initialFocus(focus) else Modifier)
                            .width(138.dp)
                            .alpha(if (active == null || highlighted) 1f else 0.45f)
                            .onFocusChanged { focused = it.isFocused }
                            .combinedClickable(
                                interactionSource = null,
                                indication = null,
                                onLongClickLabel = tr(R.string.account_menu),
                                onLongClick = { if (active == null) target = user },
                                onClick = {
                                    if (active == null) select(user)
                                    else {
                                        move(active, position)
                                        moving = null
                                    }
                                },
                            )
                            .padding(6.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                    ) {
                        val name = identity?.str("username").orEmpty()
                        val colors =
                            when ((identity?.int("id") ?: 0) % 5) {
                                1 -> listOf(Color(0xff538cff), Color(0xff143c99))
                                2 -> listOf(Color(0xffb184ef), Color(0xff59359a))
                                3 -> listOf(Color(0xff31b9ac), Color(0xff11605b))
                                4 -> listOf(Color(0xffee9279), Color(0xffa43e5a))
                                else -> listOf(Color(0xffe6aa49), Color(0xff9b580b))
                            }
                        Box(
                            Modifier.size(112.dp)
                                .drawBehind {
                                    if (highlighted) {
                                        for (side in listOf(-1, 1)) {
                                            val enabled = position + side in users.indices
                                            val tint = Color.White.copy(alpha = if (enabled) 1f else 0.22f)
                                            val tip = center + Offset(side * (size.width / 2 + 15.dp.toPx()), 0f)
                                            for (dy in listOf(-1, 1)) {
                                                val end = tip + Offset(-side * 7.dp.toPx(), dy * 8.dp.toPx())
                                                drawLine(tint, tip, end, 3.dp.toPx(), StrokeCap.Round)
                                            }
                                        }
                                    }
                                }
                                .border(
                                    3.dp,
                                    if (highlighted) Color(0xff91baff) else if (active == null && focused) Color.White else Color.Transparent,
                                    CircleShape,
                                )
                                .padding(6.dp)
                                .clip(CircleShape)
                                .background(Brush.linearGradient(colors)),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                name.take(1).uppercase(),
                                fontWeight = FontWeight.Medium,
                                fontSize = 38.sp,
                            )
                            user.image(identity?.str("profile_image_url").orEmpty())?.let {
                                AsyncImage(it, null, Modifier.fillMaxSize())
                            }
                        }
                        Text(
                            name,
                            Modifier.padding(top = 8.dp),
                            fontSize = 17.sp,
                            color = if (focused) Color.White else Muted,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
            }
        }
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(24.dp),
        ) {
            if (users.size < MAX_ACCOUNTS) {
                Text(
                    tr(R.string.add_account),
                    Modifier.onFocusChanged { linkFocused = it.isFocused }
                        .clickable(
                            interactionSource = remember { MutableInteractionSource() },
                            indication = null,
                            onClick = add,
                        )
                        .padding(vertical = 12.dp),
                    color = if (linkFocused) Color.White else Color(0xff91baff),
                    textDecoration =
                        if (linkFocused) TextDecoration.Underline else TextDecoration.None,
                    fontSize = 14.sp,
                )
                Box(Modifier.size(1.dp, 18.dp).background(Color.White.copy(.18f)))
            }
            Box(Modifier.width(214.dp)) { AutoLogin(prefs) }
        }
    }
}

private enum class AccountAction {
    MENU,
    REMOVE,
}

@Composable
private fun ProfileActions(
    user: Api,
    count: Int,
    close: () -> Unit,
    startMoving: () -> Unit,
    removed: () -> Unit,
) {
    var action by remember(user) { mutableStateOf(AccountAction.MENU) }
    var busy by remember { mutableStateOf(false) }
    var failed by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    Dialog(onDismissRequest = { if (!busy) close() }) {
        Column(
            Modifier.width(360.dp).background(Panel, Corners).padding(24.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(
                user.identity?.str("username").orEmpty(),
                fontWeight = FontWeight.Bold,
                fontSize = 20.sp,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            when (action) {
                AccountAction.MENU -> {
                    if (count > 1)
                        CatalogueButton(
                            tr(R.string.reorder_account),
                            Modifier.fillMaxWidth().initialFocus(),
                        ) {
                            startMoving()
                        }
                    CatalogueButton(tr(R.string.remove_local), Modifier.fillMaxWidth()) {
                        action = AccountAction.REMOVE
                    }
                }
                AccountAction.REMOVE -> {
                    Text(tr(R.string.confirm_local), color = Muted)
                    if (failed) Text(tr(R.string.error))
                    if (busy) CircularProgressIndicator()
                    else
                        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                            CatalogueButton(
                                tr(R.string.cancel),
                                Modifier.initialFocus(),
                                onClick = close,
                            )
                            CatalogueButton(tr(R.string.remove_account)) {
                                if (!busy) {
                                    busy = true
                                    scope.launch {
                                        if (user.logout()) {
                                            removed()
                                            close()
                                        } else {
                                            busy = false
                                            failed = true
                                        }
                                    }
                                }
                            }
                        }
                }
            }
            if (action != AccountAction.REMOVE)
                CatalogueButton(
                    tr(R.string.cancel),
                    if (count == 1) Modifier.fillMaxWidth().initialFocus()
                    else Modifier.fillMaxWidth(),
                    onClick = close,
                )
        }
    }
}

@Composable
private fun Secret(value: String, modifier: Modifier = Modifier, change: (String) -> Unit) {
    OutlinedTextField(
        value,
        change,
        singleLine = true,
        label = { Text(tr(R.string.password)) },
        visualTransformation = PasswordVisualTransformation(),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
        modifier = modifier.fillMaxWidth().remoteInput(),
    )
}

@Composable
fun PasswordLogin(server: String, back: () -> Unit, connected: (Api) -> Unit) {
    val context = androidx.compose.ui.platform.LocalContext.current.applicationContext
    val scope = rememberCoroutineScope()
    val submit = remember { FocusRequester() }
    var name by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<Int?>(null) }
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        Column(
            Modifier.width(420.dp).verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(tr(R.string.add_account), fontSize = 26.sp)
            Text(tr(R.string.shared_warning), color = Muted)
            OutlinedTextField(
                name,
                { name = it },
                label = { Text(tr(R.string.username)) },
                singleLine = true,
                modifier = Modifier.fillMaxWidth().initialFocus().remoteInput(),
            )
            Secret(password, Modifier.focusProperties { down = submit }) { password = it }
            message?.let { Text(tr(it)) }
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                CatalogueButton(
                    tr(R.string.connect),
                    Modifier.focusRequester(submit),
                    primary = true,
                ) {
                    if (!busy && name.isNotBlank() && password.isNotEmpty()) {
                        busy = true
                        scope.launch {
                            try {
                                val api = Api(context, normalizeServer(server))
                                val result =
                                    api.publicPost(
                                        "auth/login",
                                        json(
                                            "username" to name.trim(),
                                            "password" to password,
                                            "device_id" to installationId(context),
                                            "device_type" to "android_tv",
                                            "device_info" to Build.MODEL.take(64),
                                        ),
                                    )
                                api.accept(result.jsonObject)
                                connected(api)
                            } catch (e: CancellationException) {
                                throw e
                            } catch (e: HttpFailure) {
                                message = if (e.status == 428) R.string.finish_on_web else R.string.error
                            } catch (_: Exception) {
                                message = R.string.error
                            } finally {
                                busy = false
                            }
                        }
                    }
                }
                CatalogueButton(tr(R.string.cancel), onClick = back)
            }
            CatalogueButton(tr(R.string.forgot_password)) {
                if (!busy) {
                    if (name.isBlank()) {
                        message = R.string.enter_username
                    } else {
                        busy = true
                        scope.launch {
                            try {
                                Api(context, normalizeServer(server)).publicPost(
                                    "auth/forgot-password",
                                    json("username" to name.trim()),
                                )
                                message = R.string.recovery_sent
                            } catch (e: CancellationException) {
                                throw e
                            } catch (_: Exception) {
                                message = R.string.error
                            } finally {
                                busy = false
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
fun RemoveDialog(name: String, verify: Boolean, close: () -> Unit, confirm: (String) -> Unit) {
    var password by remember { mutableStateOf("") }
    Dialog(onDismissRequest = close) {
        Column(
            Modifier.width(410.dp).background(Night, Corners).padding(24.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Text(tr(R.string.remove_account) + " · " + name + " ?")
            if (verify) Secret(password) { password = it }
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                CatalogueButton(tr(R.string.cancel), Modifier.initialFocus(), onClick = close)
                CatalogueButton(tr(R.string.remove_account)) {
                    if (!verify || password.isNotEmpty()) confirm(password)
                }
            }
        }
    }
}

@Composable
fun Devices(api: Api, close: () -> Unit, logout: () -> Unit) {
    var rows by remember { mutableStateOf(emptyList<Obj>()) }
    var selected by remember { mutableStateOf<Obj?>(null) }
    var failed by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(api) {
        try {
            rows = api.rows("auth/devices")
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            failed = true
        }
    }
    Dialog(onDismissRequest = close) {
        Column(
            Modifier.width(540.dp).background(Night, Corners).padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            Text(tr(R.string.devices), fontSize = 22.sp)
            if (failed) Text(tr(R.string.error))
            LazyColumn(
                Modifier.weight(1f, fill = false),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                items(rows) { device ->
                    val date =
                        DateTimeFormatter.ofLocalizedDateTime(FormatStyle.SHORT)
                            .withZone(ZoneId.systemDefault())
                            .format(Instant.parse(device.str("last_seen_at")))
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(device.str("name"), maxLines = 1)
                            Text(
                                (if (device.str("device_type") == "web") "Web" else "Android TV") +
                                    " · " +
                                    (if (device.str("current") == "true") tr(R.string.this_device)
                                    else date),
                                color = Muted,
                                fontSize = 13.sp,
                            )
                        }
                        CatalogueButton(tr(R.string.remove_account)) { selected = device }
                    }
                }
            }
            CatalogueButton(tr(R.string.cancel), Modifier.initialFocus(), onClick = close)
        }
    }
    selected?.let { device ->
        val current = device.str("current") == "true"
        RemoveDialog(device.str("name"), !current, { selected = null }) { password ->
            selected = null
            scope.launch {
                try {
                    failed = false
                    if (current) {
                        if (api.logout()) logout() else failed = true
                    } else {
                        api.call(
                            "auth/devices/" + device.str("id"),
                            json("password" to password),
                            "DELETE",
                        )
                        rows = api.rows("auth/devices")
                    }
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    failed = true
                }
            }
        }
    }
}
