#!/bin/bash
# Run only in the disposable systemd test container after a desktop install.
set -euo pipefail
dir=/usr/libexec/ferelix-installer
test -x "$dir/show-progress"
test -x "$dir/tray"
test -x "$dir/uninstall"
test -f /etc/xdg/autostart/ferelix-tray.desktop
test -f /usr/share/applications/io.github.nicolasferec.FerelixUninstall.desktop
timeout 45 bash -c 'until /usr/libexec/ferelix-installer/ready; do sleep 1; done'

# Exercise GTK with the installed distribution bindings and a private bus.
NO_AT_BRIDGE=1 timeout 30 dbus-run-session -- xvfb-run -a /usr/bin/python3 -IB - <<'PY'
import runpy
module = runpy.run_path("/usr/libexec/ferelix-installer/tray", run_name="ferelix_tray")
app = module["Tray"]()
assert app.register()
assert app.state == "active" and app.open_item.get_sensitive()
assert all(app.lookup_action(name) for name in ("open", "start", "remove"))
assert app.indicator.get_menu()
notices = []
app.send_notification = lambda name, notice: notices.append(name)
app.notify_without_host()
assert notices == ["server"]
app.state = "setup"
app.refresh()
assert notices == ["server", "server"]
app.toggle = lambda: notices.append("unexpected toggle")
app.start_server()
assert len(notices) == 2
from pathlib import Path
marker = Path("/run/ferelix-notices/admin-notice")
marker.touch()
app.check_notice()
app.check_notice()
assert notices[2:] == ["admin"]
marker.unlink()
PY

# Replace dialogs, privilege prompts and the browser. Never click through a
# real authorization dialog or change the service being tested.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export PATH="$work:$PATH" XDG_RUNTIME_DIR="$work" LANG=C
cd "$work"
cat >zenity <<'STUB'
#!/bin/bash
echo "$*" >>dialogs
if [[ $1 == --progress ]]; then cat >phases; fi
[[ $1 != "$CANCEL" ]]
STUB
printf '%s\n' '#!/bin/sh' 'echo "$@" >request' >pkexec
printf '%s\n' '#!/bin/sh' 'touch opened' >browser
printf '%s\n' '#!/bin/sh' 'echo "$@" >session' >systemd-run
cat >loginctl <<'STUB'
#!/bin/sh
if [ "$1" = show-seat ]; then echo 2; else
    printf '%s\n' User=1000 Class=user Active=yes Remote=no "Type=$TYPE"
fi
STUB
chmod +x zenity pkexec browser systemd-run loginctl
TYPE=tty "$dir/show-progress"
test ! -e session
for TYPE in x11 wayland; do
    TYPE="$TYPE" "$dir/show-progress"
    grep -q -- '--user --machine=1000@.host' session
    grep -q '/ferelix-installer/tray' session
done
sed 's|/opt/ferelix/bin/open-ferelix|./browser|g' "$dir/status" >status
CANCEL=--progress bash status
test ! -e opened
CANCEL=--question bash status
test ! -e opened
grep -q '3/3' phases
CANCEL= LANG=fr_FR.UTF-8 bash status
test -f opened
grep -q 'Ouvrir Ferelix' dialogs
CANCEL=--question "$dir/uninstall"
test ! -e request
CANCEL= "$dir/uninstall"
grep -Eq '^/usr/bin/(rpm -e|dpkg --remove) ferelix-installer ferelix-server ferelix-runtime ferelix-ffmpeg$' request
