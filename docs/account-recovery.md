# Accounts and recovery

Ferelix uses a username and password. No SMTP configuration is needed. Older email values remain in the database for rollback, but Ferelix no longer reads, collects or returns them.

When adding or editing a user, generate a password and copy it before saving. By default the web form makes a new password temporary for 24 hours. Uncheck the option to set a permanent password. The sign-in details button copies the **current browser origin**, username and password. If you are connected through localhost or a private address, replace that address before sharing. Send details privately after saving. Clipboard access may require HTTPS or localhost.

A signed-in user can change their password in Settings with their current password. If locked out, select **Forgot password?** on the web or Android TV and enter the username. Contact the administrator independently. A request changes no credentials. The public response does not disclose account status. Ferelix processes up to ten requests per five minutes per client address, including clients behind the same proxy. Repeated requests for one account are grouped for 24 hours. Dismissal retains a 15-minute cooldown from submission.

Sign in with a full administrator account and open the bell in the web header. Check the person's identity through a known channel before resetting. The generated password is displayed only in the open dialog. It expires in 24 hours. Replace it on the web before using TV or pairing. A password change invalidates previous sessions. The requests are shared between administrators and expire after 24 hours. Dismiss an unexpected request to leave the account untouched.

## Server desktop

The Windows tray and the Linux installer companion on KDE or GNOME show a generic alert when running. Anyone with a running tray on that machine may see it. Click to open Ferelix and sign in as an administrator. The tray checks for a new timestamp every five seconds. The web inbox remains available even when the desktop is offline.

## Unraid

Docker Manager normally supplies `HOST_OS=Unraid`. Compose users can set it explicitly. Detection alone makes no outbound requests. Use an Unraid version with [API key authorization](https://docs.unraid.net/API/api-key-app-developer-authorization-flow/). The NAS web interface needs a trusted HTTPS certificate and must be reachable by both your browser and the Ferelix container.

### Connect from the dashboard

1. Open Ferelix over HTTPS. Sign in as an administrator and choose **Dashboard → Settings → Unraid notifications**. The bell also links to this section.
2. Enter the origin of the Unraid management interface, for example `https://nas.example.org:8443`. Leave out `/graphql`. Choose **Authorize in Unraid**.
3. Verify that only [notification creation](https://github.com/unraid/api/blob/main/api/src/unraid-api/graph/resolvers/notifications/notifications.resolver.ts) is selected. Approve and click the return button in the same tab within ten minutes.
4. Check for the test notification in Unraid. Ferelix saves the credential only after a successful test. A reset request sends a generic message without account details. Delivery failures leave the web request intact.

Unraid returns the key as a query parameter. Ferelix redacts it in access logs and immediately redirects to a clean URL. If using a reverse proxy, disable query string logging for `/api/v1/unraid/return` before connecting. The key is encrypted in `/config/.unraid-notifications` using the server secret. Protect that directory and its backups. Changing the server secret requires reconnecting. **Disconnect** deletes the local copy. Revoke unused keys separately in Unraid, including after a cancelled or failed setup.

### Ferelix on plain HTTP in the LAN

[Unraid allows a return over HTTP only to localhost](https://github.com/unraid/api/blob/main/web/src/utils/authorizationScopes.ts). You can leave the regular installation on HTTP and authorize once through an SSH tunnel. If SSH is already available on the NAS, run the following command on your computer, replacing the host and published port as needed.

```sh
ssh -N -L 18659:127.0.0.1:8659 root@tower.local
```

Open [Ferelix through the tunnel](http://localhost:18659/dashboard/settings#unraid) in a private browser window. Use the same steps above. Close that window and stop the tunnel with Ctrl+C after the test. The browser address must use the literal name `localhost`. No public port or permanent SSH connection is needed.

Without SSH, select **Alternative without SSH**. Enter the HTTPS origin of Unraid and create the scoped key there. In the NAS's trusted HTTPS terminal, run the following command with your actual container name. Enter the HTTPS origin and paste the key at the hidden prompt. Refresh the settings page after the test. Never paste the key into an HTTP page or into a shell command.

```sh
docker exec -it --user ferelix Ferelix /app/.venv/bin/python -m app.services.unraid
```

### Docker-managed credentials

To manage credentials outside Ferelix, bind-mount just the notification key file read-only at `/run/secrets/unraid_api_key` and set `FERELIX_UNRAID_URL` to the full HTTPS GraphQL endpoint. The key must be readable by the runtime UID. Override its path with `FERELIX_UNRAID_KEY_FILE`. This configuration takes precedence over the dashboard until the URL override is removed. No Docker socket or privileged container is required.

## Locked out of the only administrator account

Use a trusted local terminal with access to the server database. The command prompts for an existing active administrator and the new permanent password twice. It does not create accounts or grant roles.

Docker (adapt the container name):

```sh
docker exec -it --user ferelix Ferelix /app/.venv/bin/python -m app.reset_admin
```

Native Linux:

```sh
sudo -u ferelix /opt/ferelix/python/bin/python3 -IB /opt/ferelix/server/launch.py reset-admin
```

Native Windows, in an elevated PowerShell session:

```powershell
$active = (Get-ItemProperty 'HKLM:\SOFTWARE\Ferelix').Active
$bundle = Split-Path (Split-Path $active)
& "$bundle\python\python.exe" -I -B "$bundle\server\launch.py" "$env:ProgramData\Ferelix" 8659 local reset-admin
```
