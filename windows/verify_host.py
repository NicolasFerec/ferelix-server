"""Run with the isolated embedded interpreter on a Windows runner."""

import hashlib
import json
import os
import sys
from pathlib import Path


def exercise_tray():
    """Use a real Win32 window and service, but no Explorer in the CI session."""
    from ferelix_host import tray

    events = []
    notify = tray.gui.Shell_NotifyIcon
    tray.gui.Shell_NotifyIcon = lambda action, data: events.append(action)
    try:
        icon = tray.Tray()
        icon.tick(icon.window)
        icon.last_notice = 0
        marker = tray.host.DATA / "admin-notice"
        marker.touch()
        icon.check_notice()
        icon.check_notice()
        marker.unlink()
        tray.gui.DestroyWindow(icon.window)
        assert events == [tray.gui.NIM_ADD, tray.gui.NIM_MODIFY, tray.gui.NIM_MODIFY, tray.gui.NIM_DELETE], (
            events
        )
    finally:
        tray.gui.Shell_NotifyIcon = notify
    print("Tray window lifecycle passed")


def exercise_updater(cache, installer, info, arch):
    """Feed the installed updater a signed local release and install it while idle."""
    import io
    import shutil
    import tempfile

    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from ferelix_host import updates

    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    version = "999.0.0-beta.2"
    name = f"windows-{arch}.json"
    release = {
        "draft": False,
        "tag_name": "server/v" + version,
        "prerelease": True,
        "assets": [{"name": name}],
        "body": "Test update",
    }
    manifest = json.dumps(
        {**info, "version": version, "sequence": 2, "authenticode": False}
    ).encode()
    signature = key.sign(manifest, padding.PKCS1v15(), hashes.SHA256())
    downloads = []

    def fixture(url):
        if url.startswith("https://api.github.com/"):
            return io.BytesIO(json.dumps([release]).encode())
        asset = url.rsplit("/", 1)[1]
        if asset == name:
            return io.BytesIO(manifest)
        if asset == name + ".sig":
            return io.BytesIO(signature)
        assert asset in (f"windows-{arch}-0.bin", f"windows-{arch}-4.bin"), asset
        downloads.append(asset)
        return (installer.parent / asset).open("rb")

    # All substitutions live in this test process. Never replace the installed trust root.
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        updates.host.BUNDLE = root
        updates.CACHE = root / "updates"
        updates.CACHE.mkdir()
        updates.STATE = updates.CACHE / "status.json"
        updates.SETTINGS = root / "settings.json"
        updates.get = fixture
        shutil.copyfile(cache, updates.CACHE / "base.bin")
        (root / "updates.pem").write_bytes(
            key.public_key().public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )
        (root / "build.json").write_text(
            json.dumps(
                {
                    "version": "0.1.0-alpha.6",
                    "sequence": 1,
                    "arch": arch,
                    "authenticode": False,
                }
            )
        )
        updates.SETTINGS.write_text('{"automatic":false,"request":"check"}')
        assert updates.check() == 0
        state = updates.read(updates.STATE)
        assert state["status"] == "available" and not downloads, state
        assert state["size"] == info["parts"][0]["size"] + info["parts"][4]["size"]
        updates.SETTINGS.write_text(
            '{"automatic":false,"request":"apply","install":true}'
        )
        assert updates.check() == 0
        state = updates.read(updates.STATE)
        assert state["status"] == "current" and len(downloads) == 2, state
        print("Signed update installed using", downloads)


dlls = os.add_dll_directory(
    str(Path(sys.executable).parent / "packages/pywin32_system32")
)
if len(sys.argv) == 1:
    sys.path.insert(0, str(Path(__file__).parent))
    from ferelix_host import service, tray, updates
    from ferelix_host.authenticode import verify_authenticode

    assert (
        service.Service._svc_name_ == "Ferelix"
        and tray.NOTIFY
        and callable(updates.check)
    )
    try:
        verify_authenticode(__file__)
    except ValueError as error:
        print(f"Unsigned input rejected: {error}")
    else:
        raise AssertionError("Windows accepted unsigned input")

    # Exercise the actual Job and local control channel without starting an installer.
    job = service.bind_job()
    pipe = service.status_pipe()
    pipe.Close()
    print("Windows host imports passed")
else:
    from cryptography.exceptions import InvalidSignature
    from ferelix_host.release import InstallerParts, valid, verify

    if len(sys.argv) == 3:
        exercise_tray()
        bundle, output = map(Path, sys.argv[1:])
        build = json.loads((bundle / "build.json").read_bytes())
        arch = build["arch"]
        name = f"windows-{arch}.json"
        data = (output / name).read_bytes()
        signature = (output / (name + ".sig")).read_bytes()
        pem = (bundle / "updates.pem").read_bytes()
        info = verify(pem, data, signature, build["version"], arch)
        assert info["authenticode"] == build["authenticode"]
        if info["authenticode"]:
            from ferelix_host.authenticode import verify_authenticode

            verify_authenticode(output / info["file"])
        assert valid(output / info["file"], info)
        for body, sig in [
            (data, b""),
            (data + b" ", signature),
            (data, signature[::-1]),
        ]:
            try:
                verify(pem, body, sig, build["version"], arch)
            except InvalidSignature:
                continue
            raise AssertionError("Invalid manifest accepted")
    else:
        cache, installer, recipe = map(Path, sys.argv[1:])
        arch = installer.stem.split("-win-")[-1]
        parts = json.loads(recipe.read_bytes())
        with installer.open("rb") as stream:
            info = {
                "parts": parts,
                "file": installer.name,
                "size": installer.stat().st_size,
                "sha256": hashlib.file_digest(stream, "sha256").hexdigest(),
            }
        plan = InstallerParts(cache, info, arch)
        print(f"Incremental download: {plan.transfer_size} of {info['size']} bytes")
        assert set(plan.local) == {1, 2, 3}, plan.local
        assert plan.transfer_size == parts[0]["size"] + parts[4]["size"]
        exercise_updater(cache, installer, info, arch)
