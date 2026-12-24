"""Lightweight dependency-free image container and comparison helpers.

Uses pure Python `bytes`/`bytearray` so local change detection, region diffs,
cropping, and perceptual hashing work identically with or without OpenCV/NumPy.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

from reflex.contracts.frames import Region


@dataclass(frozen=True)
class RawImage:
    """Immutable RGB(A) image buffer in row-major order."""

    width: int
    height: int
    channels: int
    data: bytes

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise ValueError(f"Image dimensions must be positive, got {self.width}x{self.height}")
        if self.channels not in (1, 3, 4):
            raise ValueError(f"channels must be 1, 3, or 4, got {self.channels}")
        expected = self.width * self.height * self.channels
        if len(self.data) != expected:
            raise ValueError(f"Expected {expected} bytes for image, got {len(self.data)}")

    @classmethod
    def solid(
        cls, width: int, height: int, rgb: Tuple[int, int, int] = (20, 24, 32)
    ) -> RawImage:
        pixel = bytes((rgb[0] & 0xFF, rgb[1] & 0xFF, rgb[2] & 0xFF))
        return cls(width=width, height=height, channels=3, data=pixel * (width * height))

    def with_rect(
        self, region: Region, rgb: Tuple[int, int, int]
    ) -> RawImage:
        """Return a new image with a solid rectangle drawn in logical coordinates."""
        buf = bytearray(self.data)
        pixel = bytes((rgb[0] & 0xFF, rgb[1] & 0xFF, rgb[2] & 0xFF))
        x0 = max(0, region.x)
        y0 = max(0, region.y)
        x1 = min(self.width, region.x + region.width)
        y1 = min(self.height, region.y + region.height)
        ch = self.channels
        if ch == 4:
            pixel = pixel + b"\xff"
        elif ch == 1:
            pixel = bytes((int(0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]),))
        row_fill = pixel * max(0, x1 - x0)
        if not row_fill:
            return self
        stride = self.width * ch
        for y in range(y0, y1):
            start = y * stride + x0 * ch
            buf[start : start + len(row_fill)] = row_fill
        return RawImage(width=self.width, height=self.height, channels=ch, data=bytes(buf))

    def crop(self, region: Region) -> RawImage:
        """Extract a clamped sub-region image."""
        x0 = max(0, min(self.width, region.x))
        y0 = max(0, min(self.height, region.y))
        x1 = max(x0, min(self.width, region.x + region.width))
        y1 = max(y0, min(self.height, region.y + region.height))
        if x1 == x0 or y1 == y0:
            raise ValueError(f"Crop region {region} does not intersect {self.width}x{self.height}")
        ch = self.channels
        stride = self.width * ch
        out = bytearray((x1 - x0) * (y1 - y0) * ch)
        out_stride = (x1 - x0) * ch
        for row in range(y0, y1):
            src_start = row * stride + x0 * ch
            dst_start = (row - y0) * out_stride
            out[dst_start : dst_start + out_stride] = self.data[src_start : src_start + out_stride]
        return RawImage(width=x1 - x0, height=y1 - y0, channels=ch, data=bytes(out))

    def downsample_grayscale(self, target_width: int, target_height: int) -> RawImage:
        """Fast nearest-neighbor grayscale downsampling for local diffing."""
        tw = max(1, target_width)
        th = max(1, target_height)
        ch = self.channels
        data = self.data
        out = bytearray(tw * th)
        src_w = self.width
        src_h = self.height
        for ty in range(th):
            sy = (ty * src_h) // th
            row_base = sy * src_w * ch
            out_base = ty * tw
            for tx in range(tw):
                sx = (tx * src_w) // tw
                idx = row_base + sx * ch
                if ch == 1:
                    out[out_base + tx] = data[idx]
                else:
                    # Integer luma approximation: (77R + 150G + 29B) >> 8
                    out[out_base + tx] = (
                        77 * data[idx] + 150 * data[idx + 1] + 29 * data[idx + 2]
                    ) >> 8
        return RawImage(width=tw, height=th, channels=1, data=bytes(out))

    def downscale_max_width(self, max_width: int = 960) -> RawImage:
        """Fast nearest-neighbor color downscale keeping aspect ratio for VLM requests."""
        if max_width <= 0 or self.width <= max_width:
            return self
        target_w = max_width
        target_h = max(1, (self.height * target_w) // self.width)
        ch = self.channels
        src_w = self.width
        src_h = self.height
        data = self.data
        out = bytearray(target_w * target_h * ch)
        for ty in range(target_h):
            sy = (ty * src_h) // target_h
            src_row = sy * src_w * ch
            dst_row = ty * target_w * ch
            for tx in range(target_w):
                sx = (tx * src_w) // target_w
                si = src_row + sx * ch
                di = dst_row + tx * ch
                out[di : di + ch] = data[si : si + ch]
        return RawImage(width=target_w, height=target_h, channels=ch, data=bytes(out))


def dhash64(image: RawImage) -> int:
    """Compute a 64-bit perceptual difference hash on a 9x8 downsampled grayscale image."""
    small = image.downsample_grayscale(9, 8)
    px = small.data
    bits = 0
    for y in range(8):
        row = y * 9
        for x in range(8):
            bits = (bits << 1) | (1 if px[row + x] > px[row + x + 1] else 0)
    return bits


def hamming_similarity(hash_a: int, hash_b: int) -> float:
    """Normalized perceptual similarity in [0.0, 1.0] between two 64-bit dHashes."""
    xor_val = hash_a ^ hash_b
    # Python 3.9 compatible popcount
    diff_bits = bin(xor_val).count("1")
    return 1.0 - (diff_bits / 64.0)


def mean_abs_diff(img_a: RawImage, img_b: RawImage) -> float:
    """Normalized mean absolute pixel difference in [0.0, 1.0] for equal-sized images."""
    if img_a.width != img_b.width or img_a.height != img_b.height or img_a.channels != img_b.channels:
        raise ValueError("Images must have matching dimensions and channels for diff")
    a = img_a.data
    b = img_b.data
    length = len(a)
    if length == 0:
        return 0.0
    total = sum(abs(x - y) for x, y in zip(a, b))
    return total / (255.0 * length)


def region_similarity(img_a: RawImage, img_b: RawImage, region: Region) -> float:
    """Compute similarity in [0.0, 1.0] restricted to a specific target region."""
    crop_a = img_a.crop(region)
    crop_b = img_b.crop(region)
    return 1.0 - mean_abs_diff(crop_a, crop_b)
