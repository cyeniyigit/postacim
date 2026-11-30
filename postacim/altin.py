"""Gram altın son alış/satış fiyatları (VPS aracısı).

GNOME "gram-altin" eklentisinin kullandığı uç noktanın aynısı:

    http://82.29.178.216:5001/altin/son

Yanıt biçimi:

    {"alis": "5928.22", "birim": "Gram Altın", "id": 19624,
     "kayit_zamani": "2026-11-27 17:03:59",
     "satis": "5929.02", "tarih": "2026-11-27 17:03:59"}
"""

from __future__ import annotations

import requests

ALTIN_URL = "http://82.29.178.216:5001/altin/son"


def son_fiyatlar():
    """Son alış/satış fiyatlarını sözlük döndürür; hatalarda istisna verir.

    Sözlükte en az "alis" ve "satis" bulunmalıdır; eksikse ValueError.
    """
    yanit = requests.get(ALTIN_URL, timeout=10)
    yanit.raise_for_status()
    veri = yanit.json()
    if not isinstance(veri, dict) or "alis" not in veri or "satis" not in veri:
        raise ValueError(f"Beklenmeyen yanıt: {veri}")
    return veri


def fiyat_metni(deger):
    """'5928.22' → '5.928,22 ₺' (tr-TR binlik ayracı); okunamazsa '—'.

    Sayısal değer olduğu gibi döner; None/boş/biçimsiz değer '—' olur.
    """
    try:
        sayi = float(deger)
    except (TypeError, ValueError):
        return "—"
    metin = f"{sayi:,.2f}".translate(str.maketrans({",": ".", ".": ","}))
    return f"{metin} ₺"
