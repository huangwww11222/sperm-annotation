"""Suggest a body rectangle by following image ridges from a known head."""
from __future__ import annotations

from functools import lru_cache
import math
from pathlib import Path
from threading import Lock

import cv2
import numpy as np

from ..video_frames import FrameReadError, open_capture_at, source_signature
from . import tail_direction

_ANGLES = np.arange(32) * (2 * np.pi / 32)
_DX, _DY = np.cos(_ANGLES), np.sin(_ANGLES)
_TURNS = np.arange(-3, 4)
_proposal_lock = Lock()
PixelBox = tuple[float, float, float, float]


@lru_cache(maxsize=2)
def _gray_frame(signature: tuple, index: int) -> np.ndarray:
    source = Path(signature[0])
    capture = open_capture_at(source, index)
    try:
        ok, image = capture.read()
        if not ok:
            raise FrameReadError(f'无法读取原视频的第 {index} 帧', 404)
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        if tuple(source_signature(source)) != signature:
            raise FrameReadError('原视频已更新，请重新读取', 409)
        return gray
    finally:
        capture.release()


def _ridge_field(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return local ridge strengths and tangents for both bright and dark tails."""
    gray = gray.astype(np.float32)
    detail = gray - cv2.GaussianBlur(gray, (0, 0), 9)
    peak, tangent = np.zeros_like(gray), np.zeros_like(gray)
    for sigma in (0.9, 1.5, 2.4, 3.7):
        smooth = cv2.GaussianBlur(detail, (0, 0), sigma)
        scale = sigma ** 2 / 4
        dxx = cv2.Sobel(smooth, -1, 2, 0, scale=scale)
        dxy = cv2.Sobel(smooth, -1, 1, 1, scale=scale)
        dyy = cv2.Sobel(smooth, -1, 0, 2, scale=scale)
        delta = np.hypot(dxx - dyy, 2 * dxy)
        high = (dxx + dyy + delta) / 2
        low = (dxx + dyy - delta) / 2
        dark = np.abs(high) >= np.abs(low)
        strong, weak = np.maximum(np.abs(high), np.abs(low)), np.minimum(np.abs(high), np.abs(low))
        strength = np.maximum(strong - 0.8 * weak, 0)
        better = strength > peak
        peak[better] = strength[better]
        direction = 0.5 * np.arctan2(2 * dxy, dxx - dyy) + dark * (np.pi / 2)
        tangent[better] = direction[better]
    return peak / max(0.60, float(np.percentile(peak, 65))), tangent


def _sector_path(ridge, tangent, blocked, center, head_size, starts, sector, spacing, steps, min_length, preferred_length):
    rows, cols = ridge.shape
    cx, cy = center
    directions = np.arange(sector * 8, sector * 8 + 8)
    x, y = starts[directions].T
    paths = starts[directions, None, :]
    scores = np.zeros(len(directions))
    gaps = np.zeros(len(directions), dtype=int)
    support = np.zeros(len(directions), dtype=int)
    best = None
    for step in range(1, steps + 1):
        next_dirs = (directions[:, None] + _TURNS) % len(_ANGLES)
        xx = x[:, None] + _DX[next_dirs] * spacing
        yy = y[:, None] + _DY[next_dirs] * spacing
        xi, yi = np.rint(xx).astype(int), np.rint(yy).astype(int)
        valid = (xi >= 0) & (xi < cols) & (yi >= 0) & (yi < rows)
        xi, yi = xi.clip(0, cols - 1), yi.clip(0, rows - 1)
        alignment = np.abs(np.cos(tangent[yi, xi] - _ANGLES[next_dirs]))
        response = ridge[yi, xi]
        good = (response >= 1.2) & (alignment >= 0.65)
        evidence = np.clip(np.log1p(response) - 0.64, -0.85, 0.73)
        evidence += 0.75 * (alignment - 1) - 0.035 * _TURNS ** 2 - np.where(good, 0, 0.39)
        next_gaps = np.where(good, 0, gaps[:, None] + 1)
        next_scores = scores[:, None] + evidence
        valid &= (blocked[yi, xi] == 0) & (next_gaps <= 3)
        if paths.shape[1] > 6:
            dist2 = (xx[..., None] - paths[:, None, :-4, 0]) ** 2 + (yy[..., None] - paths[:, None, :-4, 1]) ** 2
            valid &= np.min(dist2, axis=-1) > (spacing * 1.5) ** 2
        if (step - 1) * spacing < 0.55 * head_size:
            valid &= np.hypot(xx - cx, yy - cy) > np.hypot(x - cx, y - cy)[:, None] + 0.32
        ranks = np.flatnonzero(valid.ravel())
        if not len(ranks):
            break
        ranked = ranks[np.argsort(next_scores.ravel()[ranks])[::-1]]
        selected, visited = [], set()
        for flat in ranked:
            i, j = divmod(int(flat), len(_TURNS))
            key = (xi[i, j] // 3, yi[i, j] // 3, next_dirs[i, j] // 4)
            if key not in visited:
                visited.add(key)
                selected.append((i, j))
            if len(selected) == 5:
                break
        i, j = np.array(selected).T
        x, y, directions = xx[i, j], yy[i, j], next_dirs[i, j]
        paths = np.concatenate((paths[i], np.stack((x, y), axis=1)[:, None, :]), axis=1)
        scores, gaps, support = next_scores[i, j], next_gaps[i, j], support[i] + good[i, j]
        length = step * spacing
        if length < min_length:
            continue
        for k in np.flatnonzero((gaps == 0) & (support / step >= 0.63) & (np.hypot(x - cx, y - cy) >= head_size * 1.25)):
            quality = float(scores[k] / step + 1.10 * min(1, length / preferred_length))
            if best is None or quality > best[0]:
                best = quality, paths[k].copy(), support[k] / step
    return best


def _ridge_trace(gray: np.ndarray, head: PixelBox, other_heads: list[PixelBox], *, flow: bool) -> dict:
    height, width = gray.shape
    x1, y1, x2, y2 = head
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    head_size = max(x2 - x1, y2 - y1)
    radius = 135 if flow else 255
    left, top = max(0, math.floor(cx - radius)), max(0, math.floor(cy - radius))
    right, bottom = min(width, math.ceil(cx + radius)), min(height, math.ceil(cy + radius))
    ridge, tangent = _ridge_field(gray[top:bottom, left:right])
    lx, ly = cx - left, cy - top
    blocked = np.zeros(ridge.shape, dtype=np.uint8)
    for x, y, u, v in (head, *other_heads):
        if x < right and u > left and y < bottom and v > top:
            cv2.rectangle(blocked, (math.floor(x - left) - 1, math.floor(y - top) - 1),
                          (math.ceil(u - left) + 1, math.ceil(v - top) + 1), 1, -1)
    if flow:
        blocked[np.mean(ridge > 6, axis=1) > 0.40] = 1
    spacing, max_length, preferred_length = (2.4, 104, 54) if flow else (3, 270, 205)
    min_length = max(20, 0.9 * head_size) if flow else max(50, 1.8 * head_size)
    start_radius = 3 + np.minimum((x2 - x1) / 2 / np.maximum(abs(_DX), 0.0001),
                                  (y2 - y1) / 2 / np.maximum(abs(_DY), 0.0001))
    starts = np.stack((lx + start_radius * _DX, ly + start_radius * _DY), axis=1)
    # Search all four sectors independently so a strong head halo cannot crowd out the neck.
    paths = [result for sector in range(4)
             if (result := _sector_path(ridge, tangent, blocked, (lx, ly), head_size, starts, sector,
                                        spacing, round(max_length / spacing), min_length, preferred_length)) is not None]
    if not paths:
        return _withheld('no_trace')
    paths.sort(key=lambda result: result[0], reverse=True)
    quality, path, support = paths[0]
    path += (left, top)
    x, y = path[-1]
    if min(x, y, width - x, height - y) < 5:
        return _withheld('image_border')
    if min(x - left, y - top, right - x, bottom - y) < 6:
        return _withheld('crop_border')
    alternatives = [score for score, trail, _ in paths[1:]
                    if np.linalg.norm(trail[-1] + (left, top) - path[-1]) > max(12, head_size * 0.8)]
    if alternatives and quality - max(alternatives) < 0.12:
        return _withheld('ambiguous')
    if quality < 0.80 or support < 0.69:
        return _withheld('weak')
    min_x, min_y = path.min(axis=0) - 3
    max_x, max_y = path.max(axis=0) + 3
    return {
        'bbox': [float(max(0, min(x1, min_x))), float(max(0, min(y1, min_y))),
                 float(min(width, max(x2, max_x))), float(min(height, max(y2, max_y)))],
        'tail': np.round(path, 2).tolist(),
        'reason': None,
    }


def _withheld(reason: str) -> dict:
    return {'bbox': None, 'tail': [], 'reason': reason}


def _trace(gray: np.ndarray, head: PixelBox, other_heads: list[PixelBox], *, flow: bool,
           source_width: int | None = None) -> dict:
    original = _ridge_trace(gray, head, other_heads, flow=flow)
    if original['reason'] == 'image_border':
        return original
    # Do not infer optical scale from the head alone: annotation may cover only the dark core.
    scale = float(np.clip((source_width or gray.shape[1]) / 2048, 1, 2))
    height, width = gray.shape
    center = np.array(head).reshape(2, 2).mean(0)
    left, top = np.maximum(0, np.rint(center).astype(int) - 328)
    right, bottom = np.rint(center).astype(int) + 328
    crop = gray[top:bottom, left:right]
    if min(crop.shape) < 32:
        return original
    shift = np.array([left, top])
    local = center - shift
    box = np.array(head) - np.tile(shift, 2)
    neighbors = [np.array(b) - np.tile(shift, 2) for b in other_heads
                 if b[0] < right and b[2] > left and b[1] < bottom and b[3] > top]
    path = np.asarray(original['tail']) - shift if original['tail'] else None
    margin = 3.
    if path is None or not flow:
        alt, quality = tail_direction.directional_path(crop, box, neighbors, scale, flow)
        if alt is not None and tail_direction.outward(alt, local):
            # A U-turn can bring a good path back near the head. Compare its full span.
            if path is None or (quality >= 1.2 and
                                np.linalg.norm(alt[-1]-local) > 1.2*np.linalg.norm(path-local, axis=1).max()):
                path, margin = alt, 3.5 * scale
    if path is None:
        return original
    path = tail_direction.trim_halo(path, local, max(box[2:]-box[:2]))
    if path is None:
        return _withheld('weak')
    if flow and tail_direction.outward(path, local):
        extended = tail_direction.flow_tip(crop, path, local, scale, neighbors)
    elif not flow and scale >= 1.5:
        extended = tail_direction.wet_tip(crop, path, local, neighbors)
    else:
        extended = path
    if flow:
        extended = tail_direction.flow_stop(crop, extended, local, scale)
        if len(extended) < 4:
            return _withheld('weak')
    if not tail_direction.clear(extended, crop.shape, neighbors):
        return original
    trail = extended + shift
    low = np.minimum(head[:2], trail.min(0)-margin)
    high = np.maximum(head[2:], trail.max(0)+margin)
    if len(extended) > len(path):
        tip_margin = 5 * scale if flow else 5
        low = np.minimum(low, trail[-1]-tip_margin)
        high = np.maximum(high, trail[-1]+tip_margin)
    return {'bbox': np.r_[np.maximum(low, 0), np.minimum(high, [width, height])].tolist(),
            'tail': np.round(trail, 2).tolist(), 'reason': None}


def suggest(video: Path, frame_index: int, head: PixelBox, other_heads: list[PixelBox], *, flow: bool) -> dict:
    with _proposal_lock:
        try:
            gray = _gray_frame(tuple(source_signature(video)), frame_index)
        except FileNotFoundError as exc:
            raise FrameReadError('原视频不存在', 404) from exc
        height, width = gray.shape

        def in_image(box):
            x, y, u, v = box
            return 0 <= x < u <= width and 0 <= y < v <= height

        if not in_image(head):
            raise FrameReadError('头框超出原图或尺寸无效', 422)
        neighbors = [box for box in other_heads if box != head and in_image(box)]
        return _trace(gray, head, neighbors, flow=flow)
