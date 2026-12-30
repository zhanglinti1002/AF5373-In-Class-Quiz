"""Student mini garden card for the AF5373 In-Class Quiz app.

Adapted from the participation notebook's final `draw_student_card`
(cell 6): the number of trees equals the student's total points (uncapped),
and landscape elements unlock at fixed point thresholds.

Usage:
    from garden_card import render_garden_card
    png_bytes = render_garden_card(total_points, student_id)
"""

from __future__ import annotations

import hashlib
import io
import random
from functools import lru_cache
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image

ASSETS_DIR = Path(__file__).resolve().parent / "assets"

# Unlock thresholds (same as the participation notebook)
THRESHOLD_RIVER = 10
THRESHOLD_BIRD = 20
THRESHOLD_RABIT = 30
THRESHOLD_DEER = 45
THRESHOLD_SWAN = 70
THRESHOLD_GRASS = 100
THRESHOLD_DAISY = 120
THRESHOLD_RAINBOW = 160

SWAN_WIDTH = 1.2
SWAN_HEIGHT_MULTI = 2.0


def _asset(name: str):
    path = ASSETS_DIR / name
    return Image.open(path) if path.exists() else None


def draw_student_card(fig, pos, tree_num, student_id, day=None):
    """Draw one student's garden card on a matplotlib figure."""
    ax = fig.add_axes(pos)
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 12)
    ax.axis("off")

    tree_num = max(0, int(tree_num or 0))

    seed_val = int(hashlib.md5(str(student_id).encode()).hexdigest()[:6], 16) % 100000
    np.random.seed(seed_val)
    random.seed(seed_val)

    # Big tree count on top
    ax.text(5, 9.0, str(tree_num), fontsize=48, fontweight="bold",
            color="#009900", ha="center", va="center", zorder=99)

    # Student ID below the number
    ax.text(5, 7.8, f"ID: {student_id}", fontsize=12, ha="center",
            fontweight="bold", color="navy", zorder=99)

    # Small ESG badge top-left
    ax.text(0.5, 11.2, "ESG", fontsize=13, fontweight="bold", color="#2E7D32",
            ha="left", va="center", zorder=101)

    # Background
    try:
        bg_img = _asset("sunrise.png")
        if bg_img is not None:
            ax.imshow(bg_img, extent=[0, 10, 0, 12], aspect="auto", zorder=0)
    except Exception:
        pass

    # PolyU logo top-right
    try:
        logo_img = _asset("Picture_polyulogo.png")
        if logo_img is not None:
            orig_w, orig_h = logo_img.size
            aspect_ratio = orig_w / orig_h
            h_logo = 1.2
            w_logo = h_logo * aspect_ratio
            x_right = 9.5
            x_left = x_right - w_logo
            y_top = 11.6
            y_bottom = y_top - h_logo
            ax.imshow(logo_img, extent=[x_left, x_right, y_bottom, y_top],
                      aspect="equal", zorder=100)
    except Exception:
        pass

    # Rainbow
    if tree_num > THRESHOLD_RAINBOW:
        rainbow_colors = ["#FF0000", "#FF7F00", "#FFFF00", "#00FF00",
                          "#00BFFF", "#4B0082", "#8B00FF"]
        cx, r0, w_rb = 5, 8.5, 0.3
        theta = np.linspace(np.pi / 6, 5 * np.pi / 6, 200)
        for i, c in enumerate(rainbow_colors):
            rad = r0 - i * w_rb
            x = cx + rad * np.cos(theta)
            y = 4.5 + rad * np.sin(theta)
            ax.fill_between(x, y, y - w_rb, color=c, alpha=0.4, zorder=1)

    # Ground
    xg = np.linspace(0, 10, 300)
    yg = 2.2 + 0.15 * np.sin(xg * 2)
    ax.fill_between(xg, 0, yg, color="#E6C29E", zorder=2)

    # Grass (>= 100)
    if tree_num >= THRESHOLD_GRASS:
        try:
            grass = _asset("grass.png")
            if grass is not None:
                gw = 10 * 0.8
                gh = 2.6 * 0.8
                x_right = 10.0
                ax.imshow(grass, extent=[x_right - gw, x_right, 0, gh],
                          aspect="auto", zorder=4)
        except Exception:
            pass

    # Daisies (>= 120)
    if tree_num >= THRESHOLD_DAISY:
        daisy_count = min(15, 6 + (tree_num - THRESHOLD_DAISY) // 10)
        for _ in range(daisy_count):
            fx = np.random.uniform(3.0, 9.5)
            fy = np.random.uniform(0.2, 1.4)
            theta_d = np.linspace(0, 2 * np.pi, 40)
            rd = 0.10 + 0.10 * np.abs(np.cos(5 * theta_d))
            xd = fx + rd * np.cos(theta_d)
            yd = fy + rd * np.sin(theta_d)
            ax.fill(xd, yd, color="white", edgecolor="#dcdcdc", linewidth=0.5, zorder=5)
            ax.add_patch(plt.Circle((fx, fy), 0.05, color="#f4c430", zorder=6))

    # River (> 10)
    if tree_num > THRESHOLD_RIVER:
        xr = np.linspace(0, 10, 300)
        yr = 1.8 - 0.12 * xr + 0.25 * np.sin(xr * 2.2)
        yr = np.minimum(yr, yg - 0.4)
        rhw = 0.2 + 0.05 * xr
        yru = np.minimum(yr + rhw, yg - 0.1)
        yrb = np.maximum(yr - rhw, 0.1)
        ax.fill_between(xr, yrb, yru, color="#4FB7E4", alpha=0.95, zorder=3)

    def gnd(x):
        return np.interp(x, xg, yg)

    def riv(x):
        xr = np.linspace(0, 10, 300)
        yr = 1.8 - 0.12 * xr + 0.25 * np.sin(xr * 2.2)
        yr = np.minimum(yr, yg - 0.4)
        return np.interp(x, xr, yr)

    trees = []
    tops = []

    def pine(x):
        y0 = gnd(x)
        s = np.random.uniform(0.75, 1.25) * 1.5
        c = np.random.choice(["dark", "green", "light", "gray"], p=[0.3, 0.3, 0.2, 0.2])
        if c == "dark":
            cs = ["#2A5D2A", "#367A36", "#4A9D4A"]
        elif c == "green":
            cs = ["#3A7B35", "#4BAF50", "#66BB6A"]
        elif c == "light":
            cs = ["#66BB6A", "#81C784", "#A5D6A7"]
        else:
            cs = ["#8A9A89", "#9FB39E", "#B8C9B7"]

        ax.fill([x - 0.07, x - 0.07, x + 0.07, x + 0.07],
                [y0, y0 + 0.8 * s, y0 + 0.8 * s, y0],
                "#8B5A2B", ec="k", lw=0.4, zorder=10)
        yt = y0 + 0.8 * s
        ax.fill([x - 0.65, x, x + 0.65], [yt, yt + 1.5 * s, yt],
                cs[0], ec="k", lw=0.4, zorder=10)
        ax.fill([x - 0.50, x, x + 0.50], [yt + 0.55 * s, yt + 2.1 * s, yt + 0.55 * s],
                cs[1], ec="k", lw=0.4, zorder=10)
        ax.fill([x - 0.35, x, x + 0.35], [yt + 1.1 * s, yt + 2.6 * s, yt + 1.1 * s],
                cs[2], ec="k", lw=0.4, zorder=10)
        tops.append((x, yt + 2.6 * s))
        trees.append((x, y0))

    for _ in range(tree_num):
        x = (np.random.uniform(0.8, 3.2)
             if random.random() < 0.5 else np.random.uniform(6.8, 9.2))
        pine(x)

    # Deer (> 45)
    if tree_num > THRESHOLD_DEER:
        try:
            d1 = _asset("dear1.png")
            d2 = _asset("dear2.png")
            deer_count = min(3, 1 + (tree_num - THRESHOLD_DEER) // 10)
            for _ in range(deer_count):
                xd = np.random.uniform(3.5, 6.5)
                yg_animal = gnd(xd)
                d_img = random.choice([d1, d2])
                if d_img is not None:
                    ax.imshow(d_img,
                              extent=[xd - 0.6, xd + 0.6, yg_animal - 0.05, yg_animal + 2.0],
                              aspect="equal", zorder=16)
        except Exception:
            pass

    # Swans (> 70)
    if tree_num > THRESHOLD_SWAN:
        try:
            sw = _asset("swan.png")
            swan_count = min(2, 1 + (tree_num - THRESHOLD_SWAN) // 15)
            for _ in range(swan_count):
                xs = np.random.uniform(2.5, 7.5)
                rh = riv(xs)
                w_sw = SWAN_WIDTH
                h_sw = w_sw * SWAN_HEIGHT_MULTI
                if sw is not None:
                    ax.imshow(sw, extent=[xs - w_sw, xs + w_sw, rh, rh + h_sw],
                              aspect="equal", zorder=14)
        except Exception:
            pass

    # Birds (> 20)
    if tree_num > THRESHOLD_BIRD:
        try:
            bd = _asset("bird.png")
            if len(tops) > 0 and bd is not None:
                bird_count = min(4, 1 + (tree_num - THRESHOLD_BIRD) // 10)
                selected_tops = random.sample(tops, min(bird_count, len(tops)))
                for xt, yt in selected_tops:
                    ax.imshow(bd, extent=[xt - 0.6, xt + 0.6, yt - 1.0, yt],
                              aspect="equal", zorder=15)
        except Exception:
            pass

    # Rabbits (> 30)
    if tree_num > THRESHOLD_RABIT:
        try:
            rb = _asset("rabit.png")
            if len(trees) > 0 and rb is not None:
                rabbit_count = min(4, 1 + (tree_num - THRESHOLD_RABIT) // 10)
                for _ in range(rabbit_count):
                    xt, yg_tree = random.choice(trees)
                    xr = xt + np.random.uniform(-0.6, 0.6)
                    ax.imshow(rb, extent=[xr - 0.4, xr + 0.4, yg_tree - 0.03, yg_tree + 0.8],
                              aspect="equal", zorder=99)
        except Exception:
            pass

    return ax


@lru_cache(maxsize=128)
def render_garden_card_png(tree_num: int, student_id: str, dpi: int = 140) -> bytes:
    """Render a single student card to PNG bytes (cached by points + student ID)."""
    fig = plt.figure(figsize=(5.0, 6.0), dpi=dpi)
    try:
        draw_student_card(fig, [0.0, 0.0, 1.0, 1.0], int(tree_num), str(student_id))
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=dpi, bbox_inches="tight", pad_inches=0.02)
        return buf.getvalue()
    finally:
        plt.close(fig)


def render_garden_card(points, student_id, dpi: int = 140) -> bytes:
    return render_garden_card_png(int(points or 0), str(student_id), int(dpi))
