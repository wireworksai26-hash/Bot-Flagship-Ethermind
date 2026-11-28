"""Sampul produk berupa SVG yang dibuat dari kode: tanpa berkas gambar, tanpa lisensi, tanpa teks pengguna.

Tidak ada teks dari pengguna di dalam SVG (hanya bentuk dan warna), jadi tidak ada risiko injeksi markup.
"""
from __future__ import annotations

import hashlib

PALETTES = [
    ("#F2592B", "#B8300A", "#FFB59A"),
    ("#FF7D4D", "#D9461B", "#FFD2C0"),
    ("#E8491F", "#8F2208", "#FF9C7A"),
    ("#2F3A56", "#141A2B", "#7C8DB8"),
]

# Ikon 48x48 di tengah sampul; digambar dengan stroke putih.
GLYPHS = {
    "key": '<circle cx="17" cy="24" r="8"/><path d="M25 24h18M36 24v7M42 24v5"/>',
    "link": '<path d="M20 28a7 7 0 0 0 10 0l6-6a7 7 0 0 0-10-10l-2 2"/><path d="M28 20a7 7 0 0 0-10 0l-6 6a7 7 0 0 0 10 10l2-2"/>',
    "file": '<path d="M12 6h16l10 10v26H12z"/><path d="M28 6v10h10M18 26h14M18 33h14"/>',
    "manual": '<rect x="6" y="14" width="36" height="26" rx="4"/><path d="M17 14v-4a3 3 0 0 1 3-3h8a3 3 0 0 1 3 3v4M6 26h36"/>',
}


def palette_for(sku: str) -> tuple[str, str, str]:
    digest = hashlib.sha256(sku.encode("utf-8")).digest()
    return PALETTES[digest[0] % len(PALETTES)]


def render_cover(sku: str, kind: str) -> str:
    a, b, light = palette_for(sku)
    glyph = GLYPHS.get(kind, GLYPHS["file"])
    digest = hashlib.sha256(sku.encode("utf-8")).digest()
    cx, cy = 340 + digest[1] % 80, 40 + digest[2] % 60
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 480 270" role="img" aria-hidden="true">'
        "<defs>"
        f'<linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{a}"/><stop offset="1" stop-color="{b}"/></linearGradient>'
        f'<pattern id="s" width="12" height="12" patternUnits="userSpaceOnUse" patternTransform="rotate(42)">'
        f'<line x1="0" y1="0" x2="0" y2="12" stroke="{light}" stroke-width="3" stroke-opacity="0.22"/></pattern>'
        "</defs>"
        '<rect width="480" height="270" fill="url(#g)"/>'
        '<rect width="480" height="270" fill="url(#s)"/>'
        f'<circle cx="{cx}" cy="{cy}" r="120" fill="#FFFFFF" fill-opacity="0.08"/>'
        f'<circle cx="60" cy="250" r="90" fill="#000000" fill-opacity="0.10"/>'
        '<g transform="translate(168 78) scale(2.4)" fill="none" stroke="#FFFFFF" stroke-width="2.6" '
        f'stroke-linecap="round" stroke-linejoin="round">{glyph}</g>'
        "</svg>"
    )
