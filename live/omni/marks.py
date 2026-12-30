"""Optional visual labels. Operates on decoded pixels, with no access to the desktop."""
from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class Mark:
    x: int
    y: int
    w: int
    h: int

    def point(self, width, height):
        return (round(999*self.x/(width-1)), round(999*self.y/(height-1)))


def candidates(rgb):
    """Find distinct visual regions. No templates, OCR, button names or app rules."""
    h, w = rgb.shape[:2]
    scale = max(.4, w / 1280)
    edges = cv2.Canny(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), 45, 115)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    proposals = []
    for c in contours:
        x, y, a, b = cv2.boundingRect(c)
        if min(a,b) < 11*scale or a > w*.18 or b > h*.18 or max(a/b,b/a) > 6:
            continue
        extent = cv2.contourArea(c) / (a*b)
        if extent < .38:
            continue
        proposals.append((extent*min(a,b), Mark(x+a//2, y+b//2, a, b)))
    accepted = []
    for _, box in sorted(proposals, key=lambda p: -p[0]):
        if not any(abs(old.x-box.x) < max(old.w*.49, 28*scale) and
                   abs(old.y-box.y) < max(old.h*.49, 22*scale) for old in accepted):
            accepted.append(box)
            if len(accepted) >= 80:
                break
    return sorted(accepted, key=lambda b: (round(b.y/(20*scale)), b.x))


def label(rgb):
    """Draw labels on the model input only. Keep the live desktop and evidence untouched."""
    out = rgb.copy()
    h, w = out.shape[:2]
    boxes = candidates(rgb)
    marks = {}
    occupied = []
    scale = max(.35, w/1280)
    for box in boxes:
        x, y = box.x, box.y
        idx = len(marks)+1
        font, thickness = cv2.FONT_HERSHEY_SIMPLEX, max(1, round(2*scale))
        size = .70*scale
        (tw, th), _ = cv2.getTextSize(str(idx), font, size, thickness)
        pad = max(2, round(5*scale))
        a, b = tw+2*pad, th+2*pad
        left = min(w-a-1, max(1, x-a//2))
        top = y-box.h//2-b-1
        if top < 0:
            top = y+box.h//2+1
        if top+b >= h or any(l < left+a and r > left and u < top+b and d > top
                            for l,u,r,d in occupied):
            continue
        occupied.append((left,top,left+a,top+b))
        cv2.rectangle(out,(left,top),(left+a,top+b),(255,229,16),-1)
        cv2.rectangle(out,(left,top),(left+a,top+b),(20,20,20),1)
        cv2.putText(out,str(idx),(left+pad,top+th+pad),font,size,(0,0,0),thickness,cv2.LINE_AA)
        marks[idx] = box
    return out, marks


def gallery(rgb):
    """Keep the entire frame above an enlarged contact sheet of the same pixels.

    The tiles are observations, never extra screen space. All coordinates and
    stale-region checks still refer to the original, unannotated video.
    """
    h, w = rgb.shape[:2]
    marks = dict(enumerate(candidates(rgb), start=1))
    if not marks:
        return rgb, marks
    cols = max(3, int(np.ceil(np.sqrt(len(marks)*1.45))))
    rows = (len(marks)+cols-1)//cols
    stride = max(1, w//cols)
    line = max(1, round(stride*.36))
    tile = stride + line
    out = np.full((h+rows*tile, w, 3), 38, dtype=np.uint8)
    out[:h] = rgb
    for key, box in marks.items():
        row, col = divmod(key-1, cols)
        x, y = col*stride, h+row*tile
        margin = max(1, round(stride*.02))
        r = max(1, round(min(box.w, box.h)*.06))
        roi = rgb[max(0,box.y-box.h//2-r):box.y+(box.h+1)//2+r,
                  max(0,box.x-box.w//2-r):box.x+(box.w+1)//2+r]
        scale = max(1, stride-2*margin)/max(roi.shape[:2])
        a, b = max(1, round(roi.shape[1]*scale)), max(1, round(roi.shape[0]*scale))
        left, top = x+(stride-a)//2, y+(stride-b)//2
        out[top:top+b,left:left+a] = cv2.resize(roi, (a,b), interpolation=cv2.INTER_CUBIC)
        font = cv2.FONT_HERSHEY_SIMPLEX
        thick = max(1, round(stride*.032))
        size = line/31.
        (tw, th), _ = cv2.getTextSize(str(key), font, size, thick)
        out[y+stride:y+tile, x+margin:x+stride-margin] = (255,229,16)
        pos = (x+(stride-tw)//2, y+stride+(line+th)//2)
        cv2.putText(out, str(key), pos, font, size, (0,0,0), thick, cv2.LINE_AA)
    return out, marks


def resolve(call, original, source, current, *, execute):
    """Resolve only the exact ID chosen by the model in the corresponding frame."""
    if type(call) is not dict or call.get("name") not in ("click_mark", "propose_mark"):
        return None
    expected = "click_mark" if execute else "propose_mark"
    args = call.get("arguments")
    if (call.get("name") != expected or set(call) != {"name", "arguments"} or
            type(args) is not dict or set(args) != {"id"} or type(args["id"]) is not int):
        raise ValueError("invalid_mark")
    key = args["id"]
    box = (original.marks or {}).get(key)
    if box is None or (source.marks or {}).get(key) != box:
        raise ValueError("stale_mark")
    w, h = original.size
    if source.size != original.size or current is None or current.size != original.size:
        raise ValueError("stale_mark")
    # A small menu can change without changing much of the whole desktop.
    x, y, a, b = box.x, box.y, box.w//2+4, box.h//2+4
    region = np.s_[max(0,y-b)//4:(y+b+3)//4, max(0,x-a)//4:(x+a+3)//4]
    before = original.thumbnail[region].astype(np.int16)
    for view in (source, current):
        if not before.size or np.mean(np.abs(before - view.thumbnail[region]) > 24) > .025:
            raise ValueError("stale_mark")
    x, y = box.point(w, h)
    return {"name": "click" if execute else "propose", "arguments": {"x": x, "y": y}}
