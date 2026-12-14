"""Head-anchored tangent search and conservative distal continuation in source pixels."""
from __future__ import annotations

import cv2
import numpy as np


def _field(gray, neighbors, scale, flow, center, diameter):
    """Structure tensor: the sign of a bright/dark edge does not change its tangent."""
    image = cv2.resize(gray, None, fx=1 / scale, fy=1 / scale, interpolation=cv2.INTER_AREA).astype('f')
    fine = cv2.GaussianBlur(image, (0, 0), .95) - cv2.GaussianBlur(image, (0, 0), 7)
    x = cv2.Sobel(fine, -1, 1, 0, scale=.125)
    y = cv2.Sobel(fine, -1, 0, 1, scale=.125)
    xx, xy, yy = [cv2.GaussianBlur(t, (0, 0), 2.15) for t in (x*x, x*y, y*y)]
    delta = np.hypot(xx - yy, 2*xy)
    tangent = .5 * np.arctan2(2*xy, xx - yy) + np.pi / 2
    signal = np.sqrt(delta) * delta / (xx + yy + .001)
    floor = max(.24, np.percentile(signal, 67))
    power = np.clip(np.log((signal + .05) / (floor + .05)), -1, 1.45)
    mask = np.zeros_like(image, dtype=np.uint8)
    for box in neighbors:
        l, t, r, b = np.rint(box / scale).astype(int)
        cv2.rectangle(mask, (l-2, t-2), (r+2, b+2), 1, -1)
    if flow:
        mask[np.mean(signal > 5, axis=1) > .4] = 1
        # Unlabelled debris may be stronger than the actual neck. Estimate contrast
        # relative to this head, regardless of whether it is bright or dark.
        level = np.abs(cv2.GaussianBlur(image, (0, 0), 2) - cv2.GaussianBlur(image, (0, 0), 9))
        y, x = np.ogrid[:image.shape[0], :image.shape[1]]
        radius = np.hypot(x-center[0], y-center[1])
        peak = level[radius <= diameter*.7].max(initial=0)
        debris = (level > max(9, .65*peak)) & (radius > max(17, diameter))
        mask[cv2.dilate(debris.astype('uint8'), np.ones((9, 9), np.uint8)) > 0] = 1
    return power, tangent, mask


def directional_path(gray, head, neighbors, scale, flow):
    """Search from the neck outwards. Require radial progress only near the halo."""
    center = head.reshape(2, 2).mean(0) / scale
    diameter = np.clip(max(head[2:] - head[:2]) / scale, 11, 25)
    power, tangent, mask = _field(gray, neighbors, scale, flow, center, diameter)
    rows, cols = power.shape
    angles = np.arange(64) * np.pi / 32
    vectors = np.stack([np.cos(angles), np.sin(angles)], axis=1)
    theta = np.arange(len(angles))
    path = (center + vectors * max(7, diameter * .51))[:, None, :]
    scores = np.zeros(len(angles))
    gaps = np.zeros_like(scores)
    support = np.zeros_like(scores)
    turns = np.arange(-4, 5)
    best, quality = None, .62
    candidates = []
    for step in range(1, 39 if flow else 48):
        dirs = (theta[:, None] + turns) % len(angles)
        pos = path[:, None, -1, :] + 3 * vectors[dirs]
        x, y = np.rint(pos).astype(int).transpose(2, 0, 1)
        valid = (x > 1) & (x < cols-2) & (y > 1) & (y < rows-2)
        x, y = x.clip(0, cols-1), y.clip(0, rows-1)
        alignment = np.abs(np.cos(angles[dirs] - tangent[y, x]))
        evidence = power[y, x] + 2.6 * (alignment - 1) - .40
        good = evidence > 0
        next_gaps = np.where(good, 0, gaps[:, None]+1)
        radius = np.linalg.norm(pos - center, axis=2)
        valid &= (mask[y, x] == 0) & (next_gaps <= 3)
        valid &= radius > max(6, diameter * .48) + min(step, 5) * 1.8
        if step <= 6:
            valid &= radius > np.linalg.norm(path[:, -1] - center, axis=1)[:, None] + 1.7
        else:
            distances = np.linalg.norm(pos[:, :, None, :] - path[:, None, :-4, :], axis=-1)
            valid &= np.min(distances, axis=-1) > 6
        ranks = scores[:, None] + evidence - .035 * turns**2
        # Keep spatially different paths alive through brief low-contrast gaps.
        selected, seen = [], set()
        for z in np.argsort(np.where(valid, ranks, -np.inf), axis=None)[::-1]:
            i, j = divmod(int(z), len(turns))
            if not valid[i, j]:
                break
            key = (x[i, j] // 4, y[i, j] // 4, dirs[i, j] // 5)
            if key not in seen:
                seen.add(key)
                selected.append((i, j))
            if len(selected) == 24:
                break
        if not selected:
            break
        i, j = np.array(selected).T
        theta, scores, gaps = dirs[i, j], ranks[i, j], next_gaps[i, j]
        support = support[i] + good[i, j]
        path = np.concatenate([path[i], pos[i, j, None, :]], axis=1)
        if step < 8:
            continue
        length = 3 * step
        for n in range(len(i)):
            if gaps[n] or support[n] < .63 * step:
                continue
            q = scores[n] / step + .86 * min(length / (65 if flow else 91), 1)
            q -= .009 * max(0, length - (85 if flow else 112))
            candidates.append((q, path[n, 5] - center))
            if n < 5 and q > quality:
                best, quality = path[n].copy() * scale, q
    if best is not None:
        neck = best[5] / scale - center
        if any(q >= quality - .10 and neck @ other < 0 for q, other in candidates):
            return None, 0.
    return best, quality


def outward(path, center):
    delta = path[-1] - center
    length = np.linalg.norm(np.diff(path, axis=0), axis=1).sum()
    return np.linalg.norm(delta) > .52 * length and (path[0] - center) @ delta > 0


def trim_halo(path, center, diameter):
    """Discard a circumferential prefix, never cut a genuine bend far from the head."""
    delta = path - center
    radius = np.linalg.norm(delta, axis=1)
    end = next((i for i, r in enumerate(radius) if r > 1.3*diameter), len(path)-1)
    angles = np.unwrap(np.arctan2(delta[:end+1, 1], delta[:end+1, 0]))
    if np.ptp(angles) < np.pi/2:
        return path
    last_turn = np.flatnonzero(np.abs(angles-angles[-1]) > np.pi/4)
    if not len(last_turn):
        return path
    # Keep the visible neck. A ring with no outward section is not a usable trace.
    start = last_turn[-1]+1
    if len(path)-start < 4 or radius.max() < 1.32*diameter:
        return None
    return path[start:]


def clear(points, shape, neighbors):
    if np.any(points < 3) or np.any(points >= np.array(shape[::-1]) - 3):
        return False
    return not any(np.any(np.all((points >= b[:2]-3) & (points <= b[2:]+3), axis=1)) for b in neighbors)


def flow_stop(gray, path, center, scale):
    """A downstream particle or a crossing can hijack the last part of a flow trace."""
    radius = np.linalg.norm(path - center, axis=1) / scale
    if radius.max() < 45:
        return path
    # Work only on a strip around the proposed path, not on the full video.
    low = np.maximum(0, np.floor(path.min(0) - 30*scale).astype(int))
    high = np.ceil(path.max(0) + 30*scale).astype(int)
    patch = gray[low[1]:high[1], low[0]:high[0]].astype('f')
    response = np.abs(cv2.GaussianBlur(patch, (0, 0), 1.7*scale) - cv2.GaussianBlur(patch, (0, 0), 9*scale))
    size = 2 * round(5*scale) + 1
    peaks = cv2.dilate(response, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size)))
    x, y = np.rint(path - low).astype(int).T
    trunk = peaks[y, x][(radius >= 24) & (radius < 42)]
    # Reject a sudden change in calibre/contrast, not a uniformly high-contrast tail.
    limit = max(11., 2.2 * np.median(trunk)) if len(trunk) else np.inf
    for i in np.flatnonzero(radius >= 45):
        if peaks[y[i], x[i]] > limit:
            return path[:i]
        # Check a physical span, since samples along the two paths differ in spacing.
        prev = np.flatnonzero(np.linalg.norm(path[:i] - path[i], axis=1) >= 12*scale)
        if len(prev):
            j = prev[-1]
            chord, axis = path[i] - path[j], path[j] - center
            if chord @ axis < .55 * np.linalg.norm(chord) * np.linalg.norm(axis):
                return path[:j+1]
    return path


def flow_tip(gray, path, center, scale, neighbors):
    """Extend only along a supported distal tangent, in 2048-wide equivalent pixels."""
    end = path[-1]
    direction = end - path[-min(len(path), max(6, round(len(path)*.34)))]
    direction /= max(.001, np.linalg.norm(direction))
    reach = np.linalg.norm(end-center)
    length = min(27, 94 - reach / scale)
    if length < 3 or direction @ (end-center) < .90 * reach:
        return path
    normal = np.array([-direction[1], direction[0]])
    distances = np.arange(0, length+1)
    points = end + direction * distances[:, None] * scale
    grid = points[:, None, :] + normal * np.arange(-12, 13)[None, :, None] * scale
    image = cv2.GaussianBlur(gray.astype('f'), (0, 0), scale)
    strip = cv2.remap(image, grid.astype('f'), None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    contrast = np.abs(strip[:, 4:21] - .5 * (strip[:, :17] + strip[:, 8:]))
    floor = max(1., np.median(contrast[:, [0, 1, -1, -2]]) * 1.8)
    supported = contrast[:, 3:-3].max(axis=1) > floor
    last = 0
    for i, good in enumerate(supported):
        if i >= 5 and supported[i-5:i+1].sum() < 2:
            break
        if good:
            last = i
    if last < 3 or not clear(points[:last+1], gray.shape, neighbors):
        return path
    return np.vstack((path, points[1:last+1]))


def wet_tip(gray, path, center, neighbors):
    """Continue a folded wet-mount tail across weak contrast; stay clear of prior segments."""
    length = np.linalg.norm(np.diff(path, axis=0), axis=1).sum()
    if not 65 <= length <= 230:
        return path
    point = path[-1]
    direction = point - path[-5]
    direction /= max(.001, np.linalg.norm(direction))
    folded = direction @ (point-center) <= .68 * np.linalg.norm(point-center)
    if not folded and length < 155:
        return path
    image = cv2.GaussianBlur(gray.astype('f'), (0, 0), 1.4)
    extra, hits, missing = [], [], 0
    offsets = np.arange(-12, 13)
    for _ in range(int((266-length)/5)):
        normal = np.array([-direction[1], direction[0]])
        grid = point + direction*np.arange(1, 11)[:, None, None] + normal*np.arange(-22, 23)[None, :, None]
        if np.any(grid < 0) or np.any(grid >= gray.shape[::-1]):
            break
        strip = cv2.remap(image, grid.astype('f'), None, cv2.INTER_LINEAR)
        contrast = strip[:, 10:35] - (strip[:, 2:27] + strip[:, 18:43]) * .5
        flank = np.abs(strip[:, 6:13] - (strip[:, :7] + strip[:, 12:19]) * .5)
        floor = max(.85, np.median(flank) * 1.45)
        rank = np.minimum(np.abs(contrast.mean(0))/floor, 2.2) - .006*offsets**2
        i = rank.argmax()
        if rank[i] < .85:
            missing += 1
            if missing > 2:
                break
            point = point + 5*direction
        else:
            missing = 0
            point = point + 5*direction + .6*offsets[i]*normal
            direction = direction + .034*offsets[i]*normal
            direction /= np.linalg.norm(direction)
        if np.linalg.norm(point-center) < 30 or np.linalg.norm(path[:-4]-point, axis=1).min() < 9:
            break
        if len(extra) > 4 and np.linalg.norm(np.array(extra[:-4])-point, axis=1).min() < 9:
            break
        if not clear(point[None, :], gray.shape, neighbors):
            break
        extra.append(point)
        hits.append(not missing)
    n = len(extra)-missing
    if n < 5 or np.mean(hits[:n]) < .75:
        return path
    return np.vstack((path, extra[:n]))
