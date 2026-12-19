"""API tests for dashboard endpoints."""

import asyncio
from collections import deque
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Artwork,
    AudioTrack,
    Library,
    MediaFile,
    MediaItem,
    MediaView,
    PlaybackSession,
    RecommendationRow,
    RefreshToken,
    TranscodingJob,
    User,
)
from app.models.playback_session import PlaybackSessionStatus
from app.models.transcoding import TranscodingJobStatus, TranscodingJobType
from app.services import jobs, profile_images
from app.services.transcoding.hardware import HardwareAccelerationStatus, HardwareDeviceInfo


def make_png_bytes(width: int = 20, height: int = 12) -> bytes:
    """Create a small valid PNG image for upload tests."""
    buffer = BytesIO()
    Image.new("RGB", (width, height), (220, 40, 80)).save(buffer, format="PNG")
    return buffer.getvalue()


class TestDashboardAccess:
    """Tests for dashboard access control."""

    @pytest.mark.asyncio
    async def test_dashboard_requires_admin(
        self,
        client: AsyncClient,
        test_user: User,
        auth_headers: dict[str, str],
    ) -> None:
        """Test that non-admin users cannot access dashboard."""
        response = await client.get(
            "/api/v1/dashboard/libraries",
            headers=auth_headers,
        )

        assert response.status_code == 403

    @pytest.mark.asyncio
    async def test_dashboard_admin_access(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
    ) -> None:
        """Test that admin users can access dashboard."""
        response = await client.get(
            "/api/v1/dashboard/libraries",
            headers=admin_auth_headers,
        )

        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_dashboard_unauthenticated(
        self,
        client: AsyncClient,
    ) -> None:
        """Test that unauthenticated requests are rejected."""
        response = await client.get("/api/v1/dashboard/libraries")

        assert response.status_code == 401


class TestLibraryManagement:
    """Tests for library management endpoints."""

    @pytest.mark.asyncio
    async def test_get_libraries_empty(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
    ) -> None:
        """Test getting empty library list."""
        response = await client.get(
            "/api/v1/dashboard/libraries",
            headers=admin_auth_headers,
        )

        assert response.status_code == 200
        assert response.json() == []

    @pytest.mark.asyncio
    async def test_get_libraries_with_data(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        test_library: Library,
    ) -> None:
        """Test getting library list with data."""
        response = await client.get(
            "/api/v1/dashboard/libraries",
            headers=admin_auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert len(data) == 1
        assert data[0]["name"] == test_library.name
        assert data[0]["path"] == test_library.path

    @pytest.mark.asyncio
    async def test_create_library_success(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
    ) -> None:
        """Test successful library creation."""
        response = await client.post(
            "/api/v1/dashboard/libraries",
            headers=admin_auth_headers,
            json={
                "name": "Movies",
                "path": "/media/movies",
                "library_type": "movie",
                "enabled": True,
            },
        )

        assert response.status_code == 201
        data = response.json()
        assert data["name"] == "Movies"
        assert data["path"] == "/media/movies"
        assert data["library_type"] == "movie"
        assert data["enabled"] is True
        assert data["watch_enabled"] is True
        result = await client.patch(
            f"/api/v1/dashboard/libraries/{data['id']}", headers=admin_auth_headers, json={"watch_enabled": False}
        )
        assert result.json()["watch_enabled"] is False
        listing = await client.get("/api/v1/dashboard/libraries", headers=admin_auth_headers)
        assert listing.json()[0]["watch_enabled"] is False
        assert listing.json()[0]["enabled"] is True

    @pytest.mark.asyncio
    async def test_create_library_duplicate_path(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        test_library: Library,
    ) -> None:
        """Test library creation with duplicate path fails."""
        response = await client.post(
            "/api/v1/dashboard/libraries",
            headers=admin_auth_headers,
            json={
                "name": "Different Name",
                "path": test_library.path,
                "library_type": "movie",
            },
        )

        assert response.status_code == 409

    @pytest.mark.asyncio
    async def test_update_library(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        test_library: Library,
    ) -> None:
        """Test library update."""
        response = await client.patch(
            f"/api/v1/dashboard/libraries/{test_library.id}",
            headers=admin_auth_headers,
            json={
                "name": "Updated Library",
                "enabled": False,
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["name"] == "Updated Library"
        assert data["enabled"] is False

    @pytest.mark.asyncio
    async def test_update_library_not_found(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
    ) -> None:
        """Test library update with invalid ID."""
        response = await client.patch(
            "/api/v1/dashboard/libraries/99999",
            headers=admin_auth_headers,
            json={"name": "Updated"},
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_library(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        test_library: Library,
    ) -> None:
        """Test library deletion."""
        response = await client.delete(
            f"/api/v1/dashboard/libraries/{test_library.id}",
            headers=admin_auth_headers,
        )

        assert response.status_code == 204

        # Verify deletion
        get_response = await client.get(
            "/api/v1/dashboard/libraries",
            headers=admin_auth_headers,
        )
        assert len(get_response.json()) == 0


class TestUserManagement:
    """Tests for user management endpoints."""

    @pytest.mark.asyncio
    async def test_get_users(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        test_user: User,
    ) -> None:
        """Test getting user list."""
        response = await client.get(
            "/api/v1/dashboard/users",
            headers=admin_auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        # Should have both admin and test user
        assert len(data) >= 2

    @pytest.mark.asyncio
    async def test_create_admin_user(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
    ) -> None:
        """Test creating a new admin user."""
        response = await client.post(
            "/api/v1/dashboard/users",
            headers=admin_auth_headers,
            json={
                "username": "created-admin",
                "password": "password123",
                "role": "admin",
                "language": "en",
            },
        )

        assert response.status_code == 201
        data = response.json()
        assert data["username"] == "created-admin"
        assert data["role"] == "admin"
        assert data["is_admin"] is True

    @pytest.mark.asyncio
    async def test_get_user_by_id(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        test_user: User,
    ) -> None:
        """Test getting a specific user."""
        response = await client.get(
            f"/api/v1/dashboard/users/{test_user.id}",
            headers=admin_auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["username"] == test_user.username

    @pytest.mark.asyncio
    async def test_update_user(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        test_user: User,
    ) -> None:
        """Test updating a user."""
        response = await client.patch(
            f"/api/v1/dashboard/users/{test_user.id}",
            headers=admin_auth_headers,
            json={"is_active": False},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["is_active"] is False

    @pytest.mark.asyncio
    async def test_update_user_role(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        test_user: User,
    ) -> None:
        """Test promoting a reader to admin."""
        response = await client.patch(
            f"/api/v1/dashboard/users/{test_user.id}",
            headers=admin_auth_headers,
            json={"role": "admin"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["role"] == "admin"
        assert data["is_admin"] is True

    @pytest.mark.asyncio
    async def test_cannot_remove_current_admin_role(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
    ) -> None:
        """Test admins cannot remove their own admin role."""
        response = await client.patch(
            f"/api/v1/dashboard/users/{admin_user.id}",
            headers=admin_auth_headers,
            json={"role": "reader"},
        )

        assert response.status_code == 400
        assert "admin role" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_cannot_delete_current_admin_account(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
    ) -> None:
        """Test admins cannot delete their own account."""
        response = await client.delete(
            f"/api/v1/dashboard/users/{admin_user.id}",
            headers=admin_auth_headers,
        )

        assert response.status_code == 400
        assert "own account" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_upload_and_delete_user_profile_image(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        test_user: User,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Test admins can manage user profile images."""
        monkeypatch.setattr(profile_images, "DEFAULT_PROFILE_IMAGE_DIR", str(tmp_path))

        upload_response = await client.put(
            f"/api/v1/dashboard/users/{test_user.id}/profile-image",
            headers=admin_auth_headers,
            files={"image": ("avatar.png", make_png_bytes(), "image/png")},
        )

        assert upload_response.status_code == 200
        data = upload_response.json()
        assert data["profile_image_url"] == f"/api/v1/users/{test_user.id}/profile-image"

        image_response = await client.get(
            data["profile_image_url"],
            headers=admin_auth_headers,
        )
        assert image_response.status_code == 200
        assert image_response.headers["content-type"] == "image/jpeg"
        assert image_response.content.startswith(b"\xff\xd8")

        delete_response = await client.delete(
            f"/api/v1/dashboard/users/{test_user.id}/profile-image",
            headers=admin_auth_headers,
        )

        assert delete_response.status_code == 200
        assert delete_response.json()["profile_image_url"] is None

    @pytest.mark.asyncio
    async def test_rejects_invalid_user_profile_image(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        test_user: User,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Test profile images must be valid decodable images."""
        monkeypatch.setattr(profile_images, "DEFAULT_PROFILE_IMAGE_DIR", str(tmp_path))

        response = await client.put(
            f"/api/v1/dashboard/users/{test_user.id}/profile-image",
            headers=admin_auth_headers,
            files={"image": ("avatar.png", b"fake-png", "image/png")},
        )

        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_delete_user_removes_profile_image_file(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        test_user: User,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Test deleting a user also removes their stored profile image."""
        monkeypatch.setattr(profile_images, "DEFAULT_PROFILE_IMAGE_DIR", str(tmp_path))

        upload_response = await client.put(
            f"/api/v1/dashboard/users/{test_user.id}/profile-image",
            headers=admin_auth_headers,
            files={"image": ("avatar.png", make_png_bytes(), "image/png")},
        )
        assert upload_response.status_code == 200
        stored_files = await asyncio.to_thread(lambda: list(tmp_path.glob("*.jpg")))
        assert len(stored_files) == 1

        delete_response = await client.delete(
            f"/api/v1/dashboard/users/{test_user.id}",
            headers=admin_auth_headers,
        )

        assert delete_response.status_code == 204
        assert not stored_files[0].exists()

    @pytest.mark.asyncio
    async def test_delete_user_removes_dependent_rows(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        test_user: User,
    ) -> None:
        """Test hard-deleting a user removes dependent session data."""
        media_file = MediaFile(
            file_path="/tmp/delete-user-dependencies.mp4",
            file_name="delete-user-dependencies.mp4",
            file_size=1024,
            file_extension=".mp4",
        )
        db_session.add(media_file)
        await db_session.flush()

        refresh_token = RefreshToken(
            user_id=test_user.id,
            token="dependent-refresh-token",
            expires_at=test_user.created_at,
        )
        playback_session = PlaybackSession(
            user_id=test_user.id,
            media_file_id=media_file.id,
        )
        media_view = MediaView(
            user_id=test_user.id,
            media_file_id=media_file.id,
            position_seconds=120,
            duration_seconds=7200,
        )
        db_session.add_all([refresh_token, playback_session, media_view])
        await db_session.commit()
        refresh_token_id = refresh_token.id
        playback_session_id = playback_session.id
        media_view_id = media_view.id

        response = await client.delete(
            f"/api/v1/dashboard/users/{test_user.id}",
            headers=admin_auth_headers,
        )

        assert response.status_code == 204
        db_session.expire_all()
        assert await db_session.get(User, test_user.id) is None
        assert await db_session.get(RefreshToken, refresh_token_id) is None
        assert await db_session.get(PlaybackSession, playback_session_id) is None
        assert await db_session.get(MediaView, media_view_id) is None

    @pytest.mark.asyncio
    async def test_permanent_media_delete_keeps_user_view_history(
        self,
        db_session: AsyncSession,
        test_user: User,
    ) -> None:
        """Test hard-deleting media cascades file-bound data but preserves user activity."""
        media_file = MediaFile(
            file_path="/tmp/delete-media-cascade.mp4",
            file_name="delete-media-cascade.mp4",
            file_size=1024,
            file_extension=".mp4",
        )
        db_session.add(media_file)
        await db_session.flush()

        audio_track = AudioTrack(
            media_file_id=media_file.id,
            stream_index=1,
            codec="aac",
            is_default=True,
        )
        playback_session = PlaybackSession(
            user_id=test_user.id,
            media_file_id=media_file.id,
        )
        transcoding_job = TranscodingJob(
            media_file_id=media_file.id,
            type=TranscodingJobType.HLS,
            status=TranscodingJobStatus.COMPLETED,
        )
        media_view = MediaView(
            user_id=test_user.id,
            media_file_id=media_file.id,
            position_seconds=120,
            duration_seconds=7200,
        )
        db_session.add_all([audio_track, playback_session, transcoding_job, media_view])
        await db_session.commit()
        audio_track_id = audio_track.id
        playback_session_id = playback_session.id
        transcoding_job_id = transcoding_job.id
        media_view_id = media_view.id

        await db_session.delete(media_file)
        await db_session.commit()

        db_session.expire_all()
        assert await db_session.get(AudioTrack, audio_track_id) is None
        assert await db_session.get(PlaybackSession, playback_session_id) is None
        assert await db_session.get(TranscodingJob, transcoding_job_id) is None

        stored_view = await db_session.get(MediaView, media_view_id)
        assert stored_view is not None
        assert stored_view.media_file_id is None


class TestSettingsManagement:
    """Tests for admin settings endpoints."""

    @pytest.mark.asyncio
    async def test_get_settings_includes_hardware_transcoding_device(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
    ) -> None:
        response = await client.get(
            "/api/v1/dashboard/settings",
            headers=admin_auth_headers,
        )

        assert response.status_code == 200
        assert response.json()["hardware_transcoding_device"] == "auto"
        assert response.json()["scan_workers"] == 0
        assert 1 <= response.json()["automatic_scan_workers"] <= 8

    async def test_gpu_policy_and_live_snapshot(self, client, admin_auth_headers, monkeypatch, tmp_path):
        from app.services.transcoder import FFmpegTranscoder
        from app.services.transcoding.hardware import HardwareAcceleration

        monkeypatch.setattr(HardwareAcceleration, "detect", lambda self: None)
        transcoder = FFmpegTranscoder(str(tmp_path))
        monkeypatch.setattr("app.routers.v1.dashboard.get_transcoder", lambda: transcoder)
        url = "/api/v1/dashboard/settings"
        policy = {
            "strategy": "energy",
            "order": ["pci"],
            "devices": {
                "pci": {
                    "enabled": True,
                    "priority": 3,
                    "sessions": 2,
                }
            },
        }
        response = await client.patch(url, headers=admin_auth_headers, json={"gpu_policy": policy})
        assert response.status_code == 200
        assert (await client.get(url, headers=admin_auth_headers)).json()["gpu_policy"] == policy
        assert transcoder.scheduler.policy.devices["pci"].sessions == 2
        policy["devices"]["pci"]["sessions"] = -1
        assert (await client.patch(url, headers=admin_auth_headers, json={"gpu_policy": policy})).status_code == 422
        live = "/api/v1/dashboard/hardware-transcoding/live"
        assert (await client.get(live, headers=admin_auth_headers)).json()["jobs"] == []
        assert (await client.get(live)).status_code in (401, 403)

    async def test_global_watch_setting(self, client, admin_auth_headers, test_library):
        url = "/api/v1/dashboard/settings"
        original = (await client.get(url, headers=admin_auth_headers)).json()
        assert original["library_watch_enabled"] is True
        for enabled in (False, True):
            response = await client.patch(url, headers=admin_auth_headers, json={"library_watch_enabled": enabled})
            assert response.status_code == 200
            current = (await client.get(url, headers=admin_auth_headers)).json()
            assert current["library_watch_enabled"] is enabled
            assert current["library_scan_interval_minutes"] == original["library_scan_interval_minutes"]
            listing = await client.get("/api/v1/dashboard/libraries", headers=admin_auth_headers)
            assert listing.json()[0]["watch_enabled"] is True

    async def test_scan_worker_limits(self, client, admin_auth_headers, monkeypatch):
        from app.services.scan_workers import video_budget

        monkeypatch.setattr(video_budget, "configured", video_budget.configured)
        for value in (9, -1, 2, 0):
            response = await client.patch(
                "/api/v1/dashboard/settings", headers=admin_auth_headers, json={"scan_workers": value}
            )
            if value in (9, -1):
                assert response.status_code == 422
            else:
                assert response.status_code == 200
                assert response.json()["scan_workers"] == value
                assert video_budget.limit == (value or response.json()["automatic_scan_workers"])

    @pytest.mark.asyncio
    async def test_update_hardware_transcoding_device(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        class FakeTranscoder:
            selected_device: str | None = None

            def set_hardware_device(self, device_id: str | None) -> None:
                self.selected_device = device_id

        fake_transcoder = FakeTranscoder()
        monkeypatch.setattr("app.routers.v1.dashboard.get_transcoder", lambda: fake_transcoder)

        response = await client.patch(
            "/api/v1/dashboard/settings",
            headers=admin_auth_headers,
            json={"hardware_transcoding_device": "software"},
        )

        assert response.status_code == 200
        assert response.json()["hardware_transcoding_device"] == "software"
        assert fake_transcoder.selected_device == "software"

    @pytest.mark.asyncio
    async def test_get_hardware_transcoding_status(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        status = HardwareAccelerationStatus(
            ffmpeg_path="ffmpeg",
            selected_device="auto",
            active_device_id="vaapi:/dev/dri/renderD128",
            devices=[
                HardwareDeviceInfo(
                    id="vaapi:/dev/dri/renderD128",
                    type="vaapi",
                    name="VAAPI renderD128",
                    path="/dev/dri/renderD128",
                )
            ],
        )

        class FakeTranscoder:
            def set_hardware_device(self, device_id: str | None) -> None:
                assert device_id == "auto"

            async def hardware_status(self, *, refresh: bool) -> HardwareAccelerationStatus:
                assert not refresh
                return status

        monkeypatch.setattr("app.routers.v1.dashboard.get_transcoder", FakeTranscoder)

        response = await client.get(
            "/api/v1/dashboard/hardware-transcoding",
            headers=admin_auth_headers,
        )

        assert response.status_code == 200
        assert response.json()["active_device_id"] == "vaapi:/dev/dri/renderD128"


class TestStreamsManagement:
    """Tests for admin active stream endpoints."""

    @pytest.mark.asyncio
    async def test_list_active_streams_includes_admin_acceleration_details(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
        db_session: AsyncSession,
    ) -> None:
        media_file = MediaFile(
            file_path="/media/movie.mkv",
            file_name="movie.mkv",
            file_size=1024,
            file_extension=".mkv",
            duration=120.0,
            width=3840,
            height=2160,
            codec="hevc",
        )
        db_session.add(media_file)
        await db_session.commit()
        await db_session.refresh(media_file)

        job = TranscodingJob(
            id="job-1",
            media_file_id=media_file.id,
            type=TranscodingJobType.HLS,
            status=TranscodingJobStatus.RUNNING,
            video_codec="h264",
            audio_codec="aac",
            ffmpeg_command=(
                "ffmpeg -hide_banner -y -vaapi_device /dev/dri/renderD128 "
                "-hwaccel vaapi -hwaccel_output_format vaapi -i /media/movie.mkv "
                "-c:v h264_vaapi -c:a aac -vf scale_vaapi=w=1280:h=720 playlist.m3u8"
            ),
            client_ip="127.0.0.1",
            user_agent="Test Player",
        )
        db_session.add(job)
        playback_session = PlaybackSession(
            id="session-1",
            user_id=admin_user.id,
            media_file_id=media_file.id,
            transcoding_job_id=job.id,
            play_method="Transcode",
            transcoding_type="full",
            status=PlaybackSessionStatus.ACTIVE,
            position_seconds=42.0,
            duration_seconds=120.0,
            client_ip="127.0.0.1",
            user_agent="Test Player",
        )
        db_session.add(playback_session)
        await db_session.commit()

        response = await client.get(
            "/api/v1/dashboard/streams",
            headers=admin_auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert len(data) == 1
        assert data[0]["id"] == "session-1"
        assert data[0]["transcoding_job_id"] == "job-1"
        assert data[0]["media_file_name"] == "movie.mkv"
        assert data[0]["username"] == admin_user.username
        assert data[0]["video"]["source_label"] == "4K (HEVC)"
        assert data[0]["video"]["target_label"] == "H264"
        assert data[0]["video"]["decision"] == "Transcode"
        assert data[0]["video"]["is_hardware"] is True
        assert data[0]["acceleration"]["summary"] == "Full hardware video path"
        assert data[0]["acceleration"]["device"] == "/dev/dri/renderD128"
        assert "ffmpeg_command" in data[0]["acceleration"]

    @pytest.mark.asyncio
    async def test_admin_stop_stream_kicks_playback_session(
        self,
        client: AsyncClient,
        test_user: User,
        auth_headers: dict[str, str],
        admin_user: User,
        admin_auth_headers: dict[str, str],
        db_session: AsyncSession,
    ) -> None:
        media_file = MediaFile(
            file_path="/media/direct.mkv",
            file_name="direct.mkv",
            file_size=1024,
            file_extension=".mkv",
            duration=120.0,
        )
        db_session.add(media_file)
        await db_session.commit()
        await db_session.refresh(media_file)

        playback_session = PlaybackSession(
            id="direct-session",
            user_id=test_user.id,
            media_file_id=media_file.id,
            play_method="DirectPlay",
            status=PlaybackSessionStatus.ACTIVE,
            position_seconds=12.0,
            duration_seconds=120.0,
        )
        db_session.add(playback_session)
        await db_session.commit()

        stop_response = await client.delete(
            "/api/v1/dashboard/streams/direct-session",
            headers=admin_auth_headers,
        )
        assert stop_response.status_code == 204

        heartbeat_response = await client.post(
            "/api/v1/playback-sessions/direct-session/heartbeat",
            headers=auth_headers,
            json={
                "position_seconds": 15.0,
                "duration_seconds": 120.0,
                "is_paused": False,
                "play_method": "DirectPlay",
            },
        )

        assert heartbeat_response.status_code == 200
        data = heartbeat_response.json()
        assert data["kicked"] is True
        assert data["session"]["status"] == "stopped_by_admin"


class TestJobsManagement:
    """Tests for jobs management endpoints."""

    @pytest.mark.asyncio
    async def test_get_jobs(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
    ) -> None:
        """Test getting jobs list."""
        response = await client.get(
            "/api/v1/dashboard/jobs",
            headers=admin_auth_headers,
        )

        assert response.status_code == 200
        # Should return a list (may be empty if scheduler not running)
        assert isinstance(response.json(), list)

    @pytest.mark.asyncio
    async def test_get_job_history(
        self,
        client: AsyncClient,
        admin_user: User,
        admin_auth_headers: dict[str, str],
    ) -> None:
        """Test getting job execution history."""
        response = await client.get(
            "/api/v1/dashboard/jobs/history",
            headers=admin_auth_headers,
        )

        assert response.status_code == 200
        assert isinstance(response.json(), list)

    @pytest.mark.asyncio
    async def test_history_cursor_survives_new_runs(
        self, client: AsyncClient, admin_auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now = datetime.now(UTC)
        runs = deque(jobs.JobExecutionRecord("scan", "Scan", "scheduled", now) for _ in range(25))
        monkeypatch.setattr(jobs, "_JOB_EXECUTION_HISTORY", runs)
        url = "/api/v1/dashboard/jobs/history"
        first = await client.get(url, headers=admin_auth_headers)
        assert len(first.json()) == 20
        cursor = first.json()[-1]["execution_id"]
        runs.append(jobs.JobExecutionRecord("scan", "Scan", "scheduled", now))
        second = await client.get(url, params={"before": cursor, "limit": 2}, headers=admin_auth_headers)
        assert [row["execution_id"] for row in second.json()] == [runs[4].execution_id, runs[3].execution_id]
        for params in ({"limit": 0}, {"limit": 101}, {"before": -1}):
            assert (await client.get(url, params=params, headers=admin_auth_headers)).status_code == 422


@pytest.mark.asyncio
async def test_live_playback_status(
    auth_headers: dict[str, str],
    client: AsyncClient,
    admin_auth_headers: dict[str, str],
    admin_user: User,
    db_session: AsyncSession,
) -> None:
    file = MediaFile(
        file_path="/test/live.mkv", file_name="live.mkv", file_extension=".mkv", file_size=10, duration=120
    )
    show = MediaItem(kind="series", title="Test")
    db_session.add_all([file, show])
    await db_session.flush()
    episode = MediaItem(kind="episode", title="Pilot", series_id=show.id, season_number=1, episode_number=2)
    db_session.add_all([episode, Artwork(item_id=show.id, role="poster", path="test", sha256="aaa", source="test")])
    await db_session.flush()
    db_session.add(PlaybackSession(id="live", user_id=admin_user.id, media_file_id=file.id, item_id=episode.id))
    await db_session.commit()
    revision = (await client.get("/api/v1/activity", headers=admin_auth_headers)).json()["stream_revision"]
    for payload, expected in [
        ({"is_buffering": True}, True),
        ({"is_buffering": True, "is_paused": True}, False),
        ({}, False),
    ]:
        result = await client.post("/api/v1/playback-sessions/live/heartbeat", headers=admin_auth_headers, json=payload)
        assert result.status_code == 200, result.text
        stream = (await client.get("/api/v1/dashboard/streams", headers=admin_auth_headers)).json()[0]
        assert stream["is_buffering"] is expected
        assert stream["is_paused"] == payload.get("is_paused", False)
        assert stream["series_title"] == "Test" and stream["title"] == "Pilot"
        assert stream["poster_url"].endswith("/images/poster?v=aaa")
        state = (await client.get("/api/v1/activity", headers=admin_auth_headers)).json()
        assert state["stream_count"] == 1
        assert state["stream_revision"] > revision
        revision = state["stream_revision"]
    viewer = (await client.get("/api/v1/activity", headers=auth_headers)).json()
    assert viewer["stream_count"] == viewer["stream_revision"] == 0


@pytest.mark.asyncio
async def test_row_order_and_preview(
    client: AsyncClient, admin_auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    library = Library(name="Order", path="/order")
    db_session.add(library)
    await db_session.flush()
    criteria = {"catalogue": {}, "sort": "added", "limit": 24}
    rows = [RecommendationRow(library_id=library.id, name=name, filter_criteria=criteria) for name in ["B", "A"]]
    db_session.add_all(rows)
    await db_session.commit()
    url = f"/api/v1/dashboard/libraries/{library.id}"
    ids = [row.id for row in rows]
    assert (await client.put(url + "/row-order", headers=admin_auth_headers, json=ids)).status_code == 204
    assert (await client.put(url + "/row-order", headers=admin_auth_headers, json=[ids[0]] * 2)).status_code == 409
    assert [r["id"] for r in (await client.get(url + "/recommendation-rows", headers=admin_auth_headers)).json()] == ids
    preview = await client.post(url + "/row-preview", headers=admin_auth_headers, json=criteria)
    assert preview.json() == []


@pytest.mark.asyncio
async def test_library_navigation_order(
    client: AsyncClient, admin_auth_headers: dict[str, str], auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    libraries = [Library(name=name, path=f"/{name}", enabled=name != "Hidden") for name in ("Films", "Hidden", "Shows")]
    db_session.add_all(libraries)
    await db_session.commit()
    ids = [library.id for library in reversed(libraries)]
    url = "/api/v1/dashboard/library-order"
    assert (await client.put(url, headers=auth_headers, json=ids)).status_code == 403
    assert (await client.put(url, headers=admin_auth_headers, json=ids)).status_code == 204
    for invalid in [ids[:-1], [ids[0]] * 3, [*ids, 9999]]:
        assert (await client.put(url, headers=admin_auth_headers, json=invalid)).status_code == 409
    new = Library(name="Anime", path="/anime")
    db_session.add(new)
    await db_session.commit()
    admin = await client.get("/api/v1/dashboard/libraries", headers=admin_auth_headers)
    assert [lib["id"] for lib in admin.json()] == [*ids, new.id]
    menu = await client.get("/api/v1/libraries", headers=auth_headers)
    assert [lib["id"] for lib in menu.json()] == [ids[0], ids[2], new.id]
