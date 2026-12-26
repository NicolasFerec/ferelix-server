"""MediaFile model and schema."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.services.languages import SubtitleInfo, audio_identity, subtitle_info
from app.services.track_technologies import audio_technologies, video_technologies

from .base import Base
from .media_view import MediaViewSchema
from .metadata import SeriesPreview


class MediaFile(Base):
    """Media files discovered by the scanner."""

    __tablename__ = "mediafile"

    id: Mapped[int] = mapped_column(primary_key=True)
    file_path: Mapped[str] = mapped_column(String, index=True, unique=True)
    file_identity: Mapped[str | None] = mapped_column(String)
    trailer_for: Mapped[str | None] = mapped_column(String)
    __table_args__ = (Index("ix_mediafile_trailer_for", trailer_for, sqlite_where=trailer_for.is_not(None)),)
    file_name: Mapped[str] = mapped_column(String)
    file_size: Mapped[int] = mapped_column(Integer)
    file_extension: Mapped[str] = mapped_column(String)
    thumbnail_retry_at: Mapped[datetime | None] = mapped_column(DateTime)
    thumbnail_path: Mapped[str | None] = mapped_column(String, nullable=True)
    file_modified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Video metadata (extracted via ffprobe)
    duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    codec: Mapped[str | None] = mapped_column(String, nullable=True)
    bitrate: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    scanned_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    last_scan_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    pending_probe: Mapped[str | None] = mapped_column(String(32))
    scan_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)

    # Relationships
    video_tracks: Mapped[list[VideoTrack]] = relationship(
        back_populates="media_file", cascade="all, delete-orphan", passive_deletes=True
    )
    audio_tracks: Mapped[list[AudioTrack]] = relationship(
        back_populates="media_file", cascade="all, delete-orphan", passive_deletes=True
    )
    subtitle_tracks: Mapped[list[SubtitleTrack]] = relationship(
        back_populates="media_file", cascade="all, delete-orphan", passive_deletes=True
    )

    @property
    def thumbnail_url(self) -> str | None:
        """Authenticated thumbnail endpoint for this media file."""
        if self.id is None:
            return None
        return f"/api/v1/media/{self.id}/thumbnail"


class MediaCardSchema(BaseModel):
    """Catalogue projection; tracks and server diagnostics belong to media details."""

    model_config = ConfigDict(from_attributes=True)

    tmdb_score: float | None = Field(default=None, gt=0, le=10)
    id: int
    item_id: int | None = None
    item_kind: str | None = None
    series_preview: SeriesPreview | None = None
    season_number: int | None = None
    episode_number: int | None = None
    metadata_status: str | None = None
    title: str | None = None
    year: int | None = None
    poster_url: str | None = None
    watched: bool = False
    state_revision: int = 0
    file_name: str
    file_extension: str
    thumbnail_url: str | None = None
    duration: float | None = None
    width: int | None = None
    height: int | None = None
    codec: str | None = None
    bitrate: int | None = None
    created_at: datetime
    user_view: MediaViewSchema | None = None
    in_watchlist: bool = False


class MediaFileSchema(MediaCardSchema):
    """Schema for MediaFile API responses."""

    model_config = ConfigDict(from_attributes=True)

    file_path: str
    file_name: str
    file_size: int
    file_extension: str
    thumbnail_url: str | None = None
    duration: float | None = None
    width: int | None = None
    height: int | None = None
    codec: str | None = None
    bitrate: int | None = None
    created_at: datetime
    updated_at: datetime
    scanned_at: datetime
    last_scan_attempt_at: datetime | None = None
    scan_error: str | None = None
    deleted_at: datetime | None = None
    user_view: MediaViewSchema | None = None
    in_watchlist: bool = False
    default_video_stream_index: int | None = None
    default_audio_stream_index: int | None = None
    default_subtitle_stream_index: int | None = None
    video_tracks: list[VideoTrackSchema] = []
    audio_tracks: list[AudioTrackSchema] = []
    subtitle_tracks: list[SubtitleTrackSchema] = []


class VideoTrack(Base):
    """Video track information extracted from media files."""

    __tablename__ = "video_track"

    id: Mapped[int] = mapped_column(primary_key=True)
    media_file_id: Mapped[int] = mapped_column(ForeignKey("mediafile.id", ondelete="CASCADE"), index=True)
    stream_index: Mapped[int] = mapped_column(Integer)
    codec: Mapped[str] = mapped_column(String)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bitrate: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fps: Mapped[float | None] = mapped_column(Float, nullable=True)
    language: Mapped[str | None] = mapped_column(String, nullable=True)
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)

    # Enhanced metadata for transcoding decisions
    codec_tag: Mapped[str | None] = mapped_column(String, nullable=True)
    profile: Mapped[str | None] = mapped_column(String, nullable=True)  # e.g., "High", "Main"
    level: Mapped[str | None] = mapped_column(String, nullable=True)  # e.g., "4.1", "5.1"
    pixel_format: Mapped[str | None] = mapped_column(String, nullable=True)  # e.g., "yuv420p", "yuv420p10le"
    bit_depth: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 8, 10, 12
    color_range: Mapped[str | None] = mapped_column(String, nullable=True)  # "tv", "pc"
    color_space: Mapped[str | None] = mapped_column(String, nullable=True)  # "bt709", "bt2020nc"
    color_primaries: Mapped[str | None] = mapped_column(String, nullable=True)  # "bt709", "bt2020"
    color_transfer: Mapped[str | None] = mapped_column(String, nullable=True)  # "bt709", "smpte2084", "arib-std-b67"

    dv_profile: Mapped[int | None] = mapped_column(Integer)
    dv_compatibility: Mapped[int | None] = mapped_column(Integer)
    hdr10_plus: Mapped[bool | None] = mapped_column(Boolean)
    # HDR metadata
    max_luminance: Mapped[int | None] = mapped_column(Integer, nullable=True)  # nits
    min_luminance: Mapped[float | None] = mapped_column(Float, nullable=True)  # nits
    max_cll: Mapped[int | None] = mapped_column(Integer, nullable=True)  # Content Light Level
    max_fall: Mapped[int | None] = mapped_column(Integer, nullable=True)  # Frame Average Light Level

    # Relationship
    media_file: Mapped[MediaFile] = relationship(back_populates="video_tracks")

    @property
    def technologies(self) -> list[str]:
        return video_technologies(
            self.dv_profile,
            self.codec_tag,
            self.profile,
            self.hdr10_plus,
            self.color_transfer,
            self.bit_depth,
            self.color_primaries,
        )


class AudioTrack(Base):
    """Audio track information extracted from media files."""

    __tablename__ = "audio_track"

    id: Mapped[int] = mapped_column(primary_key=True)
    media_file_id: Mapped[int] = mapped_column(ForeignKey("mediafile.id", ondelete="CASCADE"), index=True)
    stream_index: Mapped[int] = mapped_column(Integer)
    codec: Mapped[str] = mapped_column(String)
    language: Mapped[str | None] = mapped_column(String, nullable=True)
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    channels: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bitrate: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)

    # Enhanced metadata for transcoding decisions
    # NULL marks a legacy track. An empty profile means ffprobe supplied none.
    profile: Mapped[str | None] = mapped_column(String)
    sample_rate: Mapped[int | None] = mapped_column(Integer, nullable=True)  # Hz, e.g. 48000

    # Relationship
    media_file: Mapped[MediaFile] = relationship(back_populates="audio_tracks")

    @property
    def technologies(self) -> list[str]:
        return audio_technologies(self.codec, self.profile)

    @property
    def effective_language(self) -> str | None:
        return audio_identity(self.language, self.title)[0]

    @property
    def display_title(self) -> str | None:
        return audio_identity(self.language, self.title)[1]


class SubtitleTrack(Base):
    """Subtitle track information extracted from media files."""

    __tablename__ = "subtitle_track"

    id: Mapped[int] = mapped_column(primary_key=True)
    media_file_id: Mapped[int] = mapped_column(ForeignKey("mediafile.id", ondelete="CASCADE"), index=True)
    stream_index: Mapped[int] = mapped_column(Integer)
    codec: Mapped[str] = mapped_column(String)
    language: Mapped[str | None] = mapped_column(String, nullable=True)
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    hearing_impaired: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    commentary: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    is_forced: Mapped[bool] = mapped_column(Boolean, default=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)

    # Relationship
    media_file: Mapped[MediaFile] = relationship(back_populates="subtitle_tracks")

    @property
    def presentation(self) -> SubtitleInfo:
        return subtitle_info(
            self.language, self.title, forced=self.is_forced, sdh=self.hearing_impaired, commentary=self.commentary
        )


class VideoTrackSchema(BaseModel):
    """Schema for VideoTrack API responses."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    media_file_id: int
    technologies: list[str] = Field(default_factory=list)
    stream_index: int
    codec: str
    width: int | None = None
    height: int | None = None
    bitrate: int | None = None
    fps: float | None = None
    language: str | None = None
    title: str | None = None
    is_default: bool

    # Enhanced metadata
    profile: str | None = None
    level: str | None = None
    codec_tag: str | None = None
    pixel_format: str | None = None
    bit_depth: int | None = None
    color_range: str | None = None
    color_space: str | None = None
    color_primaries: str | None = None
    color_transfer: str | None = None
    max_luminance: int | None = None
    min_luminance: float | None = None
    dv_profile: int | None = None
    dv_compatibility: int | None = None
    hdr10_plus: bool | None = None
    max_cll: int | None = None
    max_fall: int | None = None


class AudioTrackSchema(BaseModel):
    """Raw container tags plus resolved audio metadata for playback clients."""

    effective_language: str | None = None
    display_title: str | None = None

    model_config = ConfigDict(from_attributes=True)

    id: int
    media_file_id: int
    technologies: list[str] = Field(default_factory=list)
    stream_index: int
    codec: str
    language: str | None = None
    title: str | None = None
    channels: int | None = None
    bitrate: int | None = None
    is_default: bool
    sample_rate: int | None = None


class SubtitleTrackSchema(BaseModel):
    """Schema for SubtitleTrack API responses."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    media_file_id: int
    stream_index: int
    codec: str
    language: str | None = None
    title: str | None = None
    presentation: SubtitleInfo | None = None
    is_forced: bool
    is_default: bool


Index("ix_pending_probe", MediaFile.id, sqlite_where=MediaFile.pending_probe.is_not(None))
