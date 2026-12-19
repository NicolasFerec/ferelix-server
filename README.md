# Ferelix

Ferelix is a self-hosted media server, similar to Plex or Jellyfin. It allows you to organize, manage, and stream your personal media collection from your own server.

For native server installation, see the [Linux DEB and RPM guide](linux/README.md) or the [Windows installer guide](windows/README.md).

See [account recovery](docs/account-recovery.md) for temporary passwords, desktop and Unraid notifications, and local administrator recovery.

## Architecture

Ferelix is organized into three main subprojects:

- **[Server](./server)** - The backend API and media management engine built with Python
- **[Web](./clients/web)** - The Vue dashboard and media player, with playback orchestration split from reusable player controls and UI helpers
- **[Android TV](./clients/android-tv)** - Native Kotlin player for Android TV 12 and newer. See the client guide for pairing, LAN discovery and APK installation.

Run one API worker per installation. The process owns the scheduler, active FFmpeg processes and per-library scan coordination; multiple workers or replicas sharing a database would break those ownership rules. The Docker command explicitly selects one worker. With a custom ASGI command, use `--workers 1`. Horizontal scaling requires a shared job queue and persistent process ownership first; it is not supported by this deployment.

[Assistant de première configuration et diagnostic du stockage](docs/server-setup.md)

[Configurer l’accès à distance avec HTTPS automatique ou un reverse proxy](docs/remote-access.md)

See the [public launch checklist](docs/launch.md) for distribution readiness and [Product releases](docs/releases.md) for Docker channels, signed Android TV downloads and publishing instructions.

## Quick Start

### Prerequisites

- **Python 3.15.3** and **[uv](https://docs.astral.sh/uv/)** - For the backend server
- **Node.js 26.15.0 LTS** and **pnpm** (version pinned in the root `package.json`)
- **ffmpeg** - For video metadata extraction and generated HLS playback

### Install Dependencies

```bash
# From the repository root
pnpm bootstrap

# Or manually
(cd server && uv sync --locked)
(cd clients/web && pnpm install --frozen-lockfile)
uv run --locked --project server prek install -t pre-commit -t pre-push
```

### Run Development Servers

```bash
# Start both backend and frontend together
pnpm dev

# Or start them separately in different terminals
pnpm dev:server   # Backend only
pnpm dev:web      # Frontend only
```

The server will be available at `http://localhost:8005` and the web client at `http://localhost:5187`.

### Transcoding Configuration

The Docker image ships Jellyfin-FFmpeg 7.1.4 and its matching `ffprobe` on `PATH`. No separate Jellyfin service is required. Outside Docker, Ferelix uses the local FFmpeg installation by default. These optional overrides select an alternative FFmpeg binary and output directories.

```bash
export FERELIX_FFMPEG_PATH=/usr/lib/jellyfin-ffmpeg/ffmpeg
export FERELIX_TRANSCODE_DIR=/tmp/ferelix-transcode
export FERELIX_THUMBNAIL_DIR=/tmp/ferelix-thumbnails
```

The player uses DirectPlay when possible, HLS remux for compatible streams in unsupported containers, audio-only transcode when only audio is incompatible, and full HLS transcode as the fallback.

### Large libraries

The dashboard's library scanner setting controls the combined number of concurrent ffprobe analyses and FFmpeg captures across all libraries and thumbnail requests. Automatic mode uses CPU affinity, physical cores where available and the cgroup v2 CPU quota. The manual range is 1–8. While Ferelix detects active playback, the limit is halved, rounded down to at least one. On systems with `nice`, these subprocesses run at reduced priority.

A scan indexes technical data first. `scanned_at` records the last successful technical scan for existing media, so unchanged files keep their position in recommendations. `last_scan_at` on the library records a completed filesystem traversal. Discovery, metadata and episode images continue independently. A completed scan can therefore leave items waiting for artwork.

Movie posters and episode stills take precedence over video captures. A black card reserves space while artwork is pending. When artwork is unavailable, Ferelix uses FFmpeg with libwebp to create a 480 × 270 WebP at quality 75. Docker stores new captures in `/config/thumbnails` by default. Existing JPEGs remain readable. Set `FERELIX_THUMBNAIL_DIR` to change the cache directory. No GPU is required for library analysis.

TMDB requests have no fixed rate cap. HTTP 429 pauses requests to the affected host according to Retry-After (one second by default). Short waits allow one immediate retry. Manual refreshes and identifications take priority over queued background work, including deferred episode stills. Running tasks finish normally. Uncached episode stills have a separate persistent queue. Automatic refresh checks ongoing series daily, ended or cancelled series every 30 days, movies released over a year ago every 90 days and newer movies every week. Each completed library scan retries unmatched movies and series with available files, independently of scheduled refreshes. Detached items and active jobs are skipped. Fully locked items skip scheduled refreshes.

Four independent metadata workers share one API process. A series and its children are processed together, and catalogue merges are serialized. Manual refreshes bypass cached TMDB JSON. Automatic refreshes reuse stable older season details for up to 30 days. Each library can use the adaptive schedule, a fixed interval or manual refresh only. TV libraries can opt into smaller 300 px TMDB stills.

Settings shows the disk space occupied by managed WebP artwork and video captures. Daily database maintenance removes expired provider data and tracks unused images. Only previously catalogued files in the cache directories are eligible for removal, after the configured grace period (at least seven days). See [metadata operations and measurements](docs/catalogue-performance.md).

Hardware transcoding is detected automatically from the devices visible to the Ferelix process. The Docker image includes `vainfo` and Mesa VAAPI drivers so AMD/Intel devices can report their codec capabilities from inside the container. Expose the host GPU first:

```bash
# AMD/Intel VAAPI
--device /dev/dri:/dev/dri

# NVIDIA NVENC/NVDEC
--runtime=nvidia
-e NVIDIA_VISIBLE_DEVICES=all
-e NVIDIA_DRIVER_CAPABILITIES=all
```

See [GPU scheduling and live HLS handoff](docs/gpu-scheduling.md) for automatic load balancing, shared session limits, energy strategies and diagnostics.

Ferelix uses `auto` by default. At startup and on hardware refresh, it tests visible devices with short video samples. The server logs the selected HDR paths per device, codec and transfer function. For each transcode it prefers a tested path that keeps frames on the GPU, then a path with memory transfers, then CPU tone mapping with hardware decoding and encoding. The server can still encode in software if no GPU is available. These probes test compatibility. Throughput depends on the movie and the hardware. Under Dashboard > Settings > Hardware Transcoding, admins can reorder GPUs, uncheck individual devices or switch acceleration off to use software encoding. The optional `FERELIX_HW_ACCEL_DEVICE` environment variable accepts `auto`, `software`, or a detected device id such as `vaapi:/dev/dri/renderD128`.

### Available Commands

Run `pnpm run` at the repository root to list all commands.

| Command | Purpose |
| --- | --- |
| `pnpm bootstrap` | Install backend and frontend dependencies and Git hooks |
| `pnpm dev` | Run migrations and start both development servers |
| `pnpm dev:server` / `pnpm dev:web` | Start one development server |
| `pnpm test` | Run all tests |
| `pnpm test:server` / `pnpm test:web` | Run backend or frontend tests |
| `pnpm type-check` (or `pnpm tc`) | Check backend and frontend types |
| `pnpm type-check:server` / `pnpm type-check:web` | Check one component's types |
| `pnpm build` | Build the web client |

## Discovery and personal playback

### Shared devices

Choose **Switch account** from the avatar menu, then **Add account** at the bottom of the screen. Sign in with a password or approve a QR code from a signed-in browser on the same Ferelix server. Anyone using the device can open a saved account. A Web password login retains the account’s full permissions, including administration. QR logins and Android TV sessions have viewer permissions.

Each installation can save up to five accounts. They appear in the order you added them by default. Switching accounts preserves the order. Removing and adding an account again puts it last.

On the account picker, press and hold a profile (hold **OK** on Android TV). On the Web, you can also right-click or press **Shift+F10**. Choose **Reorder** and use the left and right arrows to move the highlighted profile. Press **OK** or **Enter** to save the order on this device, or **Back** or **Escape** to cancel. Choose **Remove from this device** and confirm to sign out just that account here.

A single account opens directly. With several accounts, **Automatic login** opens the last account used on this installation. The setting is off by default. Each browser tab can select its own account.

Saved sessions have no inactivity timeout. Use **Connected devices** in your profile to remove your account from one installation and stop its playback. Viewer sessions require your password for remote removal. Signing out on a device removes the current account across its tabs. Other accounts stay signed in.

Search finds titles across enabled libraries without downloading the entire catalogue. Search and **My List** use paginated cards; My List belongs to the signed-in account and can be changed from a film's detail page.

Settings lets each account choose an audio language, a subtitle language, and a subtitle mode (off, forced only, or always when available). Automatic track selection happens on the server when playback opens; explicit selections in the player take priority. Matching uses language metadata and forced-track flags, not track titles. See the [playback preference contract](docs/playback-preferences.md) for client integration and fallback rules.

Text subtitle extraction is deduplicated per file, limited to 30 seconds and published atomically. Replacing a source file invalidates its subtitle cache. This follows the single-worker deployment requirement above.

## Detailed Setup

For detailed setup instructions, configuration, and development guidelines, refer to the individual README files:

- Server setup: [server/README.md](./server/README.md)
- Web setup: [clients/web/README.md](./clients/web/README.md)
- Metadata providers, local storage and viewing continuity: [docs/metadata-and-viewing.md](./docs/metadata-and-viewing.md)

## License

The [server](server/LICENSE) is licensed under **AGPL-3.0-only**.
The [web client](clients/web/LICENSE) and [Android TV client](clients/android-tv/app/src/main/assets/GPL-3.0.txt) remain under **GPL-3.0-only**.
See [LICENSE](LICENSE) for the scope of each license.
For use of the Ferelix name and logo, see the [trademark policy](TRADEMARKS.md).

If you modify the server and let users interact with it remotely, prominently
offer those users the corresponding source of your version over the network
at no charge, as required by section 13 of the AGPL. For official Docker
images, the image revision identifies the matching source commit.

## Daily development

From the repository root, run `pnpm bootstrap` once to install Python and web dependencies, then `pnpm dev` to start both servers. Node.js 26.15.0 LTS is required. Stop both servers with Ctrl+C; if either server fails, the other is stopped too. Occupied ports are reported before migrations run.

The launcher loads optional `.env` and `.env.local` files from the root and each component directory. Component values override root values; exported shell variables take precedence. Vite also loads its usual mode-specific environment files.

The backend applies Alembic migrations before starting and watches only `server/app/`. SQLite defaults to `server/ferelix.db`. Worktree setup installs dependencies and copies environment files, but does not copy the database.

Root commands: `pnpm test`, `pnpm type-check`, `pnpm build`, `pnpm dev:server`, and `pnpm dev:web`. Frontend dependencies and their lockfile stay in `clients/web/`; root scripts delegate to that package.

### Git hooks

Run `nvm use` and `pnpm bootstrap` from the repository root. Bootstrap installs
[prek](https://prek.j178.dev/) from the server development dependencies and registers
both Git hooks. Keep pnpm and uv on your PATH when committing or pushing.

- **Pre-commit** checks staged files with the shared checks, Ruff and ty for Python, and Biome for the web client. API changes regenerate both the OpenAPI schema and TypeScript types in one pass.
- **Pre-push** runs vue-tsc for web changes.

If a hook rewrites files, review the diff, stage the intended changes and retry.
To regenerate the API files manually, run `pnpm sync:api`. To inspect hook selection
without modifying files, run `uv run --locked --project server prek run --dry-run --all-files`
and add `--stage pre-push` for the push checks.

### Playback quality

Playback creates an owned session before attaching a media URL. The session grants access only to that film and its HLS timelines; authenticated heartbeats renew a ten-minute idle lease without changing native video URLs. Closing the session or changing credentials invalidates subsequent media requests. HLS starts and heartbeats carry a generation so delayed requests cannot replace a newer timeline.

On POSIX hosts, FFmpeg pauses once it has approximately 120 seconds of playable output ahead and resumes below 60 seconds. It is resumed before shutdown so a suspended process can terminate. Segment readiness gates the pause; the thresholds are not exact output caps because FFmpeg buffers and flushes packets. `FERELIX_TRANSCODE_AHEAD_SECONDS` can adjust the upper threshold (minimum 30 seconds). Non-POSIX hosts currently do not pause ahead-of-playback encoding.

The web client checks HEVC Main and Main 10 support on its HLS playback path using MediaSource and MediaCapabilities (or native HLS where available). Supported video is copied into HLS; incompatible audio can be converted independently. An unsupported decoder still requires video transcoding.

Automatic NVIDIA encoding uses VBR with CQ 19 and high-quality tuning instead of NVENC's default 2 Mb/s. Software H.264 uses CRF 18. Explicit bitrate requests take precedence. Automatic quality uses a variable bitrate and can require more bandwidth than the HEVC source when converting to H.264.

Copied video retains its original HDR signal. For 10-bit 4:2:0 HEVC, AV1 and VP9 transcoded to H.264, Ferelix probes HDR10 and HLG separately. NVIDIA uses CUDA with Reinhard when available. Integrated and discrete GPUs can use VA-API with video processing, Vulkan/libplacebo or OpenCL. Intel Quick Sync is also probed. The Vulkan path uses the same DRM render node for decoding, tone mapping and encoding. NVIDIA can fall back to OpenCL. Missing filters, unsupported formats or subtitle burn-in can require software filtering with `zscale` and `tonemap`. Hardware encoding remains available in that case.

### Dependency compatibility

TypeScript stays on `~5.9.3` because `openapi-typescript` 7.13 requires TypeScript 5 and `vue-tsc` 3.4.1 cannot load the TypeScript 7 compiler. When upgrading, run both `pnpm type-check:web` and `pnpm --dir clients/web generate-api-types`.

### Authentication and local storage

Accounts are created by administrators in the dashboard; `/api/v1/auth/register` also requires administrator authentication. First-run setup creates the initial administrator atomically.

Set `SECRET_KEY` to manage the signing key yourself. Otherwise Ferelix generates a private persistent `.secret_key` in the backend working directory (or `/config/.secret_key` in Docker). Keep it private and backed up; changing it invalidates existing tokens. `FERELIX_SECRET_KEY_FILE` can override its location. Installations previously using the public development key must sign in again.

Profile images are stored in `/config/images/profile` in Docker and `server/images/profile` for local development. `FERELIX_PROFILE_IMAGE_DIR` overrides this location.

The web lockfile also refreshes transitive dependencies. `pnpm-workspace.yaml` overrides `glob` and `minimatch` to patched releases; `clients/web/patches/@redocly__openapi-core@1.34.25.patch` adapts Redocly's minimatch import so OpenAPI generation remains compatible. A regression test exercises URL-header matching through this patched code. Remove the patch when the generator supports the maintained dependency directly.

### Runtime versions

The project uses Python 3.15.3, Node.js 26.15.0 LTS, uv 0.13.15 and pnpm 12.29.0. Root and backend `.python-version` files select Python for uv; `.nvmrc` selects Node for nvm and CI. Docker uses the same pinned versions.

Before working in a new terminal, run `nvm use` from the repository, then `pnpm bootstrap` and `pnpm dev`. If the selected Node version is missing, run `nvm install` first. Python is installed automatically by uv when needed. The OS Python and nvm default for other repositories are not changed.
