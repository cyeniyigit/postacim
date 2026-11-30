"""Microsoft OAuth2 oturumu (Outlook.com IMAP/SMTP).

Microsoft, 16 Eylül 2024'ten beri Outlook.com (kişisel Hotmail/Live/MSN
dahil) hesaplarında IMAP/POP/SMTP için **Basic authentication**'ı tamamen
kapatmıştır; uygulama parolası dahil kullanıcı adı + parola girişi
reddedilir. Yalnız **OAuth2 (Modern Auth / XOAUTH2)** kabul edilir.

Bu modül Google akışının (`google_oturum.py`) Microsoft karşılığıdır:

- IMAP/SMTP: SASL **XOAUTH2** (Biçim sağlayıcıdan bağımsız aynıdır;
  `imap.py`'te ortaktır.)
- Uç noktalar: `consumers` kiracı (yalnız kişisel Microsoft hesapları).
- Kapsamlar: IMAP okuma + SMTP gönderme + `offline_access` (refresh
  token yalnız bu kapsam istenince verilir).

## Akış

1. **İstemci kimliği** (`client_id`) kullanıcının Azure portalındaki
   uygulama kaydından gelir ve `~/.config/postacim/
   microsoft_istemci.json` içinde 0600 izinle durur (depoya girmez).
   Genel (public/native) istemcide `client_secret` gerekmez; varsa
   gönderilir.
2. **Yetkilendirme:** yerel bir HTTP sunucusu (loopback) açılır,
   tarayıcıda Microsoft oturum açılır; `code` loopback'e döner.
   PKCE (S256) kullanılır.
3. **Token** çağıran tarafça saklanır (`hesap.json`, 0600).
4. **Yenileme:** erişim token'ı ~1 saat ömürlüdür; `token_al()` süresi
   geçince refresh token ile sessizce yeniler.

Referanslar: Microsoft identity platform (learn.microsoft.com/entra/
identity-platform/v2-protocols), Outlook.com IMAP/SMTP ayarları
(support.microsoft.com — "POP, IMAP and SMTP settings for Outlook.com").
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import stat
import threading
import time
import urllib.parse
import webbrowser

import requests

# Microsoft uç noktaları — kişisel hesaplar "consumers" kiracısı
# (canlı doğrulandı: authorize → login.live.com'a yönlendirir).
AUTH_UC = (
    "https://login.microsoftonline.com/consumers/oauth2/v2.0/authorize"
)
TOKEN_UC = (
    "https://login.microsoftonline.com/consumers/oauth2/v2.0/token"
)

# Kapsamlar: IMAP okuma + SMTP gönderme; offline_access OLMADAN refresh
# token verilmez (Microsoft kuralı).
KAPSAM_IMAP = "https://outlook.office.com/IMAP.AccessAsUser.All"
KAPSAM_SMTP = "https://outlook.office.com/SMTP.Send"
KAPSAM_OFFLINE = "offline_access"
KAPSAMLAR = [KAPSAM_IMAP, KAPSAM_SMTP, KAPSAM_OFFLINE]

# İstemci kimliği dosyası (kullanıcının Azure kurulumundan)
ISTEMCI_DOSYA = os.path.join(
    os.path.expanduser("~"), ".config", "postacim", "microsoft_istemci.json"
)

# Postacım'ın gömülü Microsoft OAuth istemcisi: Thunderbird'ün herkese
# açık masaüstü istemci kimliği (Mozilla kaynak kodunda belgeli; PKCE
# ile kullanılır, gizli anahtara gerek yoktur). Dosya yoksa bu kimlik
# kullanılır — kullanıcı Azure kaydı yapmak zorunda kalmasın. Kendi
# kaydını isteyen ISTEMCI_DOSYA'ya yazarak ezebilir.
GOMULU_ISTEMCI = {
    "client_id": "9e5f94bc-e8a4-4e73-b8be-63364c29d753",
}

# Outlook aile domains: sağlayıcı tespiti için (imap.py kullanır)
OUTLOOK_ETKİ_ALANLARI = (
    "outlook.com", "outlook.com.tr", "hotmail.com", "hotmail.com.tr",
    "hotmail.co.uk", "live.com", "live.com.tr", "msn.com", "passport.com",
)


def saglayici_tespit(eposta: str) -> str | None:
    """E-posta alan adından sağlayıcıyı tahmin eder ('microsoft' | None).

    Kayıtta `saglayici` alanı varsa ona bakılır; bu işlev yalnız yedeğidir
    (eski kayıtlar / elle düzenlenmiş hesaplar için).
    """
    alan = (eposta or "").rsplit("@", 1)[-1].lower().strip()
    if not alan:
        return None
    for etki in OUTLOOK_ETKİ_ALANLARI:
        if alan == etki or alan.endswith("." + etki):
            return "microsoft"
    return None


class OturumHatasi(Exception):
    """OAuth2 akışı başarısız."""


class YetkiHatasi(OturumHatasi):
    """Kullanıcı izin vermedi ya da istemci kimliği reddedildi."""


# ------------------------------------------------------------ istemci kimliği

def istemci_yukle(yol: str = ISTEMCI_DOSYA) -> dict:
    """İstemci kimliğini okur; `client_id` zorunlu, `client_secret` isteğe.

    Kabul edilen biçimler: düz `{"client_id": ...}` (Azure Application
    (client) ID), `{"clientId": ...}` / `{"appid": ...}` varyantları ve
    `{"client_id": ..., "client_secret": ...}` (gizli istemci) kaydı.
    Dosya yoksa **gömülü istemci** (`GOMULU_ISTEMCI`) kullanılır —
    kullanıcı Azure kaydı yapmak zorunda kalmasın.
    """
    try:
        with open(yol, "r", encoding="utf-8") as f:
            veri = json.load(f)
    except (OSError, ValueError):
        if GOMULU_ISTEMCI.get("client_id"):
            return {"client_id": GOMULU_ISTEMCI["client_id"]}
        raise OturumHatasi(
            f"İstemci kimliği okunamadı: {yol} — Azure portalından aldığınız "
            "Application (client) ID değerini JSON olarak kaydedin "
            '(örn. {"client_id": "00000000-..."}).'
        )
    kayit = veri if isinstance(veri, dict) else {}
    cid = (
        kayit.get("client_id") or kayit.get("clientId")
        or kayit.get("appid") or ""
    )
    if not cid:
        raise OturumHatasi("İstemci kimliği eksik (client_id).")
    kimlik = {"client_id": str(cid)}
    gizli = kayit.get("client_secret") or kayit.get("clientSecret") or ""
    if gizli:
        kimlik["client_secret"] = str(gizli)
    return kimlik


def istemci_kaydet(kimlik: dict, yol: str = ISTEMCI_DOSYA) -> dict:
    """İstemci kimliğini 0600 izinle yazar; normalleştirilmiş kayıt döner.

    Google'dan farklı olarak burada kaynak **dosya yolu değil sözlük**tür —
    Azure'da indirilecek "client_secret dosyası" olmadığından kimlik
    arayüzde (ya da elle hazırlanan JSON dosyasından) sağlanır.
    """
    cid = (
        kimlik.get("client_id") or kimlik.get("clientId")
        or kimlik.get("appid") or ""
    )
    if not cid:
        raise OturumHatasi("İstemci kimliği eksik (client_id).")
    kayit = {"client_id": str(cid)}
    gizli = kimlik.get("client_secret") or kimlik.get("clientSecret") or ""
    if gizli:
        kayit["client_secret"] = str(gizli)
    dizin = os.path.dirname(yol)
    os.makedirs(dizin, exist_ok=True)
    os.chmod(dizin, stat.S_IRWXU)
    gecici = yol + ".tmp"
    with open(gecici, "w", encoding="utf-8") as f:
        json.dump(kayit, f, ensure_ascii=False)
    os.replace(gecici, yol)
    os.chmod(yol, stat.S_IRUSR | stat.S_IWUSR)  # 0600
    return kayit


# ------------------------------------------------------------------ PKCE döngüsü

def _yerel_sunucu() -> tuple[http.server.HTTPServer, list, threading.Event]:
    """Tek istek bekleyen yerel yetkilendirme sunucusu açar.

    Microsoft `http://localhost:<port>?code=...` çağırır (kayıt
    platformu "Mobil ve masaüstü uygulamalar" ise bağlantı noktası
    serbesttir); kod yakalanır, tarayıcıya "bağlantı tamamlandı"
    sayfası gösterilir. Hata durumunda `error`/`error_description`
    döner (Microsoft `error_description` kullanır).
    """
    sonuc: list[dict] = []

    class Isleyici(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (BaseHTTPRequestHandler)
            sorgu = urllib.parse.urlparse(self.path)
            parametreler = urllib.parse.parse_qs(sorgu.query)
            kod = (parametreler.get("code") or [""])[0]
            hata = (parametreler.get("error") or [""])[0]
            aciklama = (parametreler.get("error_description") or [""])[0]
            if kod or hata:
                sonuc.append({
                    "code": kod,
                    "error": hata,
                    "error_description": aciklama,
                })
                sayfa = (
                    "<html><head><meta charset='utf-8'>"
                    "<title>Postacım</title></head>"
                    "<body style='font-family:sans-serif;text-align:center;"
                    "padding-top:3em'>"
                    "<h2>✓ Postacım bağlandı</h2>"
                    "<p>Bu pencereyi kapatabilirsiniz.</p></body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(sayfa)))
                self.end_headers()
                self.wfile.write(sayfa)
                olay.set()
            else:
                # Microsoft'un yönlendirmesi değil: sessizce 404
                self.send_response(404)
                self.end_headers()

        def log_message(self, *args):  # sessizlik
            pass

    sunucu = http.server.HTTPServer(("127.0.0.1", 0), Isleyici)
    olay = threading.Event()
    threading.Thread(target=sunucu.serve_forever, daemon=True).start()
    return sunucu, sonuc, olay


def yetkilendir(
    kullanici: str,
    istemci: dict | None = None,
    kapsamlar: list[str] | None = None,
    beklemek: int = 300,
) -> dict:
    """Tarayıcıda yetkilendirme akışını yürütür; token kaydı döndürür.

    Döndürülen kayıt: {"access_token", "refresh_token", "sona_erme",
    "kapsam"}. Kaydı çağıran saklar (hesap.json).
    """
    istemci = istemci or istemci_yukle()

    # PKCE
    dogrulayici = secrets.token_urlsafe(64)[:96]
    meydan_okuma = base64.urlsafe_b64encode(
        hashlib.sha256(dogrulayici.encode("ascii")).digest()
    ).decode("ascii").rstrip("=")

    sunucu, sonuc, olay = _yerel_sunucu()
    port = sunucu.server_address[1]
    yonlendirme = f"http://localhost:{port}"
    try:
        parametreler = {
            "client_id": istemci["client_id"],
            "redirect_uri": yonlendirme,
            "response_type": "code",
            "scope": " ".join(kapsamlar or KAPSAMLAR),
            "response_mode": "query",
            "prompt": "select_account",  # doğru hesap seçilebilsin
            "code_challenge": meydan_okuma,
            "code_challenge_method": "S256",
        }
        if kullanici:
            parametreler["login_hint"] = kullanici
        adres = AUTH_UC + "?" + urllib.parse.urlencode(parametreler)
        if not webbrowser.open_new(adres):
            raise OturumHatasi(
                "Tarayıcı açılamadı; adresi elle açın:\n" + adres
            )
        if not olay.wait(beklemek):
            raise OturumHatasi("Yetkilendirme zaman aşımına uğradı.")
        ilk = sonuc[0] if sonuc else {}
        if ilk.get("error"):
            detay = ilk.get("error_description") or ilk["error"]
            raise YetkiHatasi("İzin verilmedi: " + str(detay))
        kod = ilk.get("code")
        if not kod:
            raise YetkiHatasi("Yetkilendirme kodu alınamadı.")
        token = _token_degistir(istemci, {
            "grant_type": "authorization_code",
            "code": kod,
            "redirect_uri": yonlendirme,
            "client_id": istemci["client_id"],
            "code_verifier": dogrulayici,
        })
        token["kullanici"] = kullanici
        return token
    finally:
        sunucu.shutdown()
        sunucu.server_close()


def _token_degistir(istemci: dict, veri: dict) -> dict:
    """Token isteğini yürütür; standart token kaydına çevirir."""
    veri = dict(veri)
    gizli = istemci.get("client_secret")
    if gizli:
        veri["client_secret"] = gizli  # gizli (web) istemcide şart
    try:
        yanit = requests.post(TOKEN_UC, data=veri, timeout=30)
    except requests.RequestException as exc:
        raise OturumHatasi(f"Token isteği başarısız: {exc}") from exc
    try:
        icerik = yanit.json()
    except ValueError:
        icerik = {}
    if yanit.status_code != 200:
        aciklama = icerik.get("error_description") or icerik.get("error") \
            or yanit.text[:200]
        raise YetkiHatasi(f"Token alınamadı ({yanit.status_code}): {aciklama}")
    erisim = icerik.get("access_token", "")
    tazeleme = icerik.get("refresh_token", "")
    if not erisim:
        raise OturumHatasi("Sunucudan erişim token'ı gelmedi.")
    omur = int(icerik.get("expires_in", 3600) or 3600)
    return {
        "access_token": erisim,
        "refresh_token": tazeleme,
        "sona_erme": int(time.time()) + max(omur - 60, 30),
        "kapsam": (icerik.get("scope") or "").split(" "),
    }


def tazele(token_kaydi: dict, istemci: dict | None = None) -> dict:
    """Erişim token'ını refresh token ile yeniler; kaydı güncel döndürür."""
    istemci = istemci or istemci_yukle()
    tazeleme = (token_kaydi or {}).get("refresh_token", "")
    if not tazeleme:
        raise OturumHatasi(
            "Refresh token yok — hesabı yeniden yetkilendirmek gerek."
        )
    # Kapsam geçirilmez: Microsoft refresh token'ın kapsamını korur.
    yeni = _token_degistir(istemci, {
        "grant_type": "refresh_token",
        "refresh_token": tazeleme,
        "client_id": istemci["client_id"],
    })
    kayit = dict(token_kaydi)
    kayit["access_token"] = yeni["access_token"]
    kayit["sona_erme"] = yeni["sona_erme"]
    if yeni.get("refresh_token"):
        kayit["refresh_token"] = yeni["refresh_token"]
    if yeni.get("kapsam"):
        kayit["kapsam"] = yeni["kapsam"]
    return kayit


def token_al(
    kayit: dict,
    istemci: dict | None = None,
    tazele_islevi=None,
) -> str:
    """Geçerli erişim token'ını döndürür; süresi geçtiyse yeniler.

    `tazele_islevi(kayit)` verilirse yenilenen kayıt saklamak için ona
    verilir (ör. hesabı hesap.json'a yazan işlev). Geçerli token varsa
    ağa hiç gidilmez ve istemci kimliği bile okunmaz.
    """
    kayit = kayit or {}
    if time.time() < int(kayit.get("sona_erme", 0) or 0) - 30:
        return kayit.get("access_token", "")
    istemci = istemci or istemci_yukle()
    yeni = tazele(kayit, istemci)
    if tazele_islevi is not None:
        try:
            tazele_islevi(yeni)
        except Exception:
            pass
    return yeni["access_token"]
