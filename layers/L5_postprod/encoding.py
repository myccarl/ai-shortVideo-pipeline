"""Shared H.264 settings for the post-production chain.

The final video is re-encoded several times (concat with transitions → burned captions →
delivery compress). Each lossy pass costs a little sharpness, so the in-between files are
written near-lossless and only the delivery file is compressed for the platforms.
"""
from __future__ import annotations

# near-lossless working copies: a re-encode of these is not visibly worse than the source
INTERMEDIATE_VIDEO_ARGS: list[str] = [
    "-c:v", "libx264", "-preset", "medium", "-crf", "14", "-pix_fmt", "yuv420p",
]


def delivery_scale_filter(short_side: int) -> str:
    """Scale so the SHORT side is ``short_side`` (vertical 720x1280 → 1080x1920,
    horizontal 1280x720 → 1920x1080), with Lanczos for a sharper upscale."""
    s = int(short_side)
    return f"scale='if(lte(iw,ih),{s},-2)':'if(lte(iw,ih),-2,{s})':flags=lanczos"
