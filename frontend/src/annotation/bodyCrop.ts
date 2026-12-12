import { clamp, type Handle } from './geometry'

export type PixelBox = [number, number, number, number]
export type PixelPoint = [number, number]

export interface BodyProposal {
  bbox: PixelBox | null
  tail: PixelPoint[]
  reason: 'no_trace' | 'image_border' | 'crop_border' | 'ambiguous' | 'weak' | null
}

export interface BodyCropItem {
  targetId: string
  frameIndex: number
  head: PixelBox
  bbox: PixelBox | null
}

export function bodyCrop(head: PixelBox, width: number, height: number, expanded: boolean): PixelBox {
  const scale = expanded ? 2 : 1
  const side = Math.max(8 * (head[2] - head[0]), 8 * (head[3] - head[1]), Math.max(width, height) / 6) * scale
  const cx = (head[0] + head[2]) / 2
  const cy = (head[1] + head[3]) / 2
  return [Math.max(0, cx - side / 2), Math.max(0, cy - side / 2),
    Math.min(width, cx + side / 2), Math.min(height, cy + side / 2)]
}

export function oppositeCorners(a: PixelPoint, b: PixelPoint): PixelBox {
  return [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])]
}

export function coversHead(box: PixelBox, head: PixelBox) {
  return box[0] <= head[0] && box[1] <= head[1] && box[2] >= head[2] && box[3] >= head[3]
}

export function adjustBodyBox(box: PixelBox, dx: number, dy: number, width: number, height: number, handle: Handle | null): PixelBox {
  const [left, top, right, bottom] = box
  if (!handle) {
    dx = clamp(dx, -left, width - right)
    dy = clamp(dy, -top, height - bottom)
    return [left + dx, top + dy, right + dx, bottom + dy]
  }
  const west = handle.endsWith('w'), north = handle.startsWith('n')
  const minWidth = Math.min(2, right - left), minHeight = Math.min(2, bottom - top)
  return [
    west ? clamp(left + dx, 0, right - minWidth) : left,
    north ? clamp(top + dy, 0, bottom - minHeight) : top,
    west ? right : clamp(right + dx, left + minWidth, width),
    north ? bottom : clamp(bottom + dy, top + minHeight, height),
  ]
}
