#!/usr/bin/env python3
"""Gram altın modülü + üst çubuk paneli testi (çevrimdışı).

Kapsar:
- altin modülü: fiyat_metni biçimleme (tr-TR binlik ayracı, bozuk değer),
  son_fiyatlar() doğrulama (alis/satis alanları) + ağ hatası (sahte istekle)
- arayüz: üst çubukta altın paneli (deprem panelinin solunda); kuyruk
  sonucu paneli günceller; hata sonucu paneli bozmaz

Kullanim:  xvfb-run -a .venv/bin/python tests/altin_test.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

os.environ["POSTACIM_GUNCELLEME"] = "0"  # gerçek ağ denetimi asla başlamasın

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from postacim.config import Ayarlar  # noqa: E402
from postacim.ews import Klasor  # noqa: E402
from postacim import altin  # noqa: E402
import postacim.ui as ui_mod  # noqa: E402

HATALAR = []


def kontrol(kosul, mesaj):
    if kosul:
        print(f"  ✓ {mesaj}")
    else:
        HATALAR.append(mesaj)
        print(f"  !! {mesaj}")


YANIT = {
    "alis": "5928.22", "birim": "Gram Altın", "id": 19624,
    "kayit_zamani": "2026-11-27 17:03:59",
    "satis": "5929.02", "tarih": "2026-11-27 17:03:59",
}


class SahteYanit:
    def __init__(self, veri):
        self._veri = veri

    def raise_for_status(self):
        pass

    def json(self):
        return self._veri


class SahteIstemci:
    def __init__(self, hesap: dict):
        self.hesap = hesap

    def klasor_listesi(self):
        return [Klasor(kimlik="inbox", ad="Gelen Kutusu", toplam=0,
                       okunmamis=0)]

    def mesajlar(self, klasor="inbox", sayfa_boyutu=50, offset=0, arama="",
                 alan="konu", tam=False, tazele=True):
        return [], 0

    def guncelle(self, klasorler=None):
        return {}

    def cozumle(self, metin, en_fazla=20):
        return []

    def mesaj_detay(self, mesaj):
        return mesaj

    def okundu_isaretle(self, mesaj, okundu=True):
        mesaj.okundu = okundu

    def tasi(self, mesaj, hedef="deleteditems"):
        pass

    def mesaj_mime(self, mesaj_id):
        return b"From: x\r\n\r\n"


def bekle(uygulama, saniye):
    bitis = time.time() + saniye
    while time.time() < bitis:
        uygulama.update()
        time.sleep(0.05)


def test_altin():
    print("\n— altin modülü (çevrimdışı) —")

    kontrol(altin.fiyat_metni("5928.22") == "5.928,22 ₺",
            f"fiyat_metni: tr-TR biçimli ({altin.fiyat_metni('5928.22')})")
    kontrol(altin.fiyat_metni(5928.22) == "5.928,22 ₺",
            "fiyat_metni: sayısal değer de biçimlenir")
    kontrol(altin.fiyat_metni(None) == "—" and
            altin.fiyat_metni("abc") == "—" and
            altin.fiyat_metni("") == "—",
            "fiyat_metni: bozuk değer '—'")

    eski_get = altin.requests.get
    altin.requests.get = lambda *a, **k: SahteYanit(YANIT)
    try:
        fiyatlar = altin.son_fiyatlar()
        kontrol(fiyatlar["alis"] == "5928.22" and fiyatlar["satis"] == "5929.02",
                "son_fiyatlar(): yanıt döndürülür")
    finally:
        altin.requests.get = eski_get

    # eksik alan ValueError; ağ hatası istisna (ui _altin_cek çevirir)
    altin.requests.get = lambda *a, **k: SahteYanit({"alis": "1"})
    try:
        altin.son_fiyatlar()
        kontrol(False, "alis/satis yoksa ValueError")
    except ValueError:
        kontrol(True, "alis/satis yoksa ValueError")
    finally:
        altin.requests.get = eski_get

    def bozuk(*a, **k):
        raise altin.requests.ConnectionError("kopu")

    altin.requests.get = bozuk
    try:
        altin.son_fiyatlar()
        kontrol(False, "bağlantı hatası istisna vermeli")
    except altin.requests.RequestException:
        kontrol(True, "bağlantı hatası RequestException verir")
    finally:
        altin.requests.get = eski_get


def main() -> int:
    test_altin()

    dizin = tempfile.mkdtemp(prefix="altin_test_")
    yol = os.path.join(dizin, "hesap.json")
    with open(yol, "w", encoding="utf-8") as f:
        json.dump({
            "hesaplar": [
                {"id": "kurum001", "ad": "Kurum", "tur": "ews",
                 "sunucu": "mail.ornek.gov.tr", "kullanici": "KURUM\\kisi",
                 "parola": "sifre", "yontem": "ntlm", "son_klasor": "inbox"},
            ],
            "aktif": "kurum001",
            "tema": "light", "otomatik_yenile": 0,
        }, f, ensure_ascii=False, indent=2)

    eski_ayarlar, eski_kur = ui_mod.Ayarlar, ui_mod.Postacim._istemci_kur
    ui_mod.Ayarlar = lambda: Ayarlar(yol)
    ui_mod.Postacim._istemci_kur = lambda self, hesap: SahteIstemci(hesap)

    import tkinter.messagebox as messagebox
    eski_error = messagebox.showerror
    messagebox.showerror = lambda *a, **k: HATALAR.append(f"showerror {a}")

    uygulama = None
    try:
        uygulama = ui_mod.Postacim()
        bekle(uygulama, 2)

        # --- panel var ve deprem panelinin solunda ---
        kontrol(getattr(uygulama, "altin_paneli", None) is not None and
                uygulama.altin_paneli.winfo_exists(),
                "üst çubukta altın paneli var")
        bekle(uygulama, 0.5)
        kontrol(uygulama.altin_paneli.winfo_rootx() <
                uygulama.deprem_paneli.winfo_rootx(),
                "altın paneli deprem panelinin solunda")

        # --- kuyruk sonucu: alış/satış gösterilir ---
        uygulama._sonuc_isle(("altin", YANIT))
        kontrol("Alış" in uygulama.altin_alis.cget("text") and
                "5.928,22 ₺" in uygulama.altin_alis.cget("text"),
                f"panelde alış fiyatı var "
                f"({uygulama.altin_alis.cget('text')!r})")
        uygulama.update()  # configure sonrası yerleşim yeniden hesaplansın
        kontrol(uygulama.altin_alis.winfo_width() >= 110,
                f"altın paneli daraltılmamış "
                f"({uygulama.altin_alis.winfo_width()}px)")
        kontrol("Satış" in uygulama.altin_satis.cget("text") and
                "5.929,02 ₺" in uygulama.altin_satis.cget("text"),
                f"panelde satış fiyatı var "
                f"({uygulama.altin_satis.cget('text')!r})")

        # --- bozuk veri '—' gösterilir, çökmez ---
        uygulama._sonuc_isle(("altin", {"alis": None, "satis": "x"}))
        kontrol("—" in uygulama.altin_alis.cget("text") and
                "—" in uygulama.altin_satis.cget("text"),
                "bozuk değerlerde '—'")

        # --- hata sonucu paneli bozmaz, durum çubuğu yazar ---
        uygulama._sonuc_isle(("altin", YANIT))
        uygulama._sonuc_isle(("altin_hata", None, "ConnectionError: kopu"))
        kontrol(uygulama.altin_paneli.winfo_exists(),
                "hata sonucu paneli bozmaz")
    finally:
        ui_mod.Ayarlar, ui_mod.Postacim._istemci_kur = eski_ayarlar, eski_kur
        messagebox.showerror = eski_error
        if uygulama:
            uygulama.destroy()

    if HATALAR:
        print(f"\n{len(HATALAR)} hata:")
        for h in HATALAR:
            print(f"  !! {h}")
        return 1
    print("\n✓ altın testleri geçti")
    return 0


if __name__ == "__main__":
    sys.exit(main())
