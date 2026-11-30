"""Application credential distributed with Ferelix; installations may override it."""

import os

# This application read credential is intentionally distributed with the server.
# It is public in source distributions and must never grant account write access.
DEFAULT_TMDB_TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJhdWQiOiI0MjI3ZmZiOGZmMWNlMjQyNDhiY2U0YjlhZDZlMGQ0YSIsIm5iZiI6MTYyMjc5Nzc4NC45OTUwMDAxLCJzdWIiOiI2MGI5ZWRkODE4Yjc1MTAwNDE5ZDA3YTkiLCJzY29wZXMiOlsiYXBpX3JlYWQiXSwidmVyc2lvbiI6MX0.mvZRHw1jaEmyieVLW709oFL1lbXHSXGj78NdQt1cLoc"


def tmdb_token() -> str:
    return os.environ.get("FERELIX_TMDB_TOKEN", "").strip() or DEFAULT_TMDB_TOKEN
