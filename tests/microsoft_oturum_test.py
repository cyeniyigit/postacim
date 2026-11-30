"""Microsoft OAuth2 oturumu testleri (çevrimdışı).

Kapsam:
- Sağlayıcı tespiti (outlook.com/hotmail/outlook.com.tr → microsoft)
- İstemci kimliği kaydetme/okuma (0600; client_secret isteğe bağlı)
- Token yenileme (requests.post sahte yanıtlarla; kapsam geçilmez)
- token_al: geçerli token ağa gitmez, bayat token yenilenir
- yetkilendirme: loopback + PKCE + kod değişimi (sahte tarayıcı)
- ImapIstemci: sağlayıcı seçimi + sağlayıcıya göre hata metinleri
  + giden_guvenli çıkarımı (587 → STARTTLS)
- Microsoft IMAP/SMTP XOAUTH2 girişi (sahte imaplib/smtplib ile)

Ağ erişimi YOK — tüm Microsoft uçları sahte yanıtlarla karşılanır.
"""

import base64
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from unittest import mock

KOK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, KOK)

from postacim import microsoft_oturum  # noqa: E402
from postacim.ews import EwsYetkiHatasi  # noqa: E402
from postacim.imap import ImapIstemci  # noqa: E402

ISTEMCI = {"client_id": "00000000-1111-2222-3333-444444444444"}


def _yanit(veri: dict, durum: int = 200):
    """requests.post için sahte yanıt."""
    class Yanit:
        status_code = durum
        text = json.dumps(veri)

        def json(self):
            return veri
    return Yanit()


class SaglayiciTest(unittest.TestCase):
    def test_outlook_ailesi(self):
        for adres in (
            "a@outlook.com", "a@outlook.com.tr", "a@hotmail.com",
            "a@hotmail.com.tr", "a@live.com", "a@msn.com",
            "B@Outlook.COM",
        ):
            self.assertEqual(
                microsoft_oturum.saglayici_tespit(adres), "microsoft", adres
            )

    def test_gmail_degil(self):
        self.assertIsNone(microsoft_oturum.saglayici_tespit("a@gmail.com"))
        self.assertIsNone(microsoft_oturum.saglayici_tespit("a@meb.gov.tr"))
        self.assertIsNone(microsoft_oturum.saglayici_tespit(""))
        # outlook.office365.com altı kurum alanları değil — ama "outlook"
        # ile başlayan alan adı çocuğu yakalanmalı (outlook.com.tr zaten listede)
        self.assertEqual(
            microsoft_oturum.saglayici_tespit("x@altdom.outlook.com"),
            "microsoft",
        )


class IstemciTest(unittest.TestCase):
    def setUp(self):
        self.dizin = tempfile.mkdtemp()
        self.yol = os.path.join(self.dizin, "microsoft_istemci.json")

    def test_kaydet_ve_oku(self):
        kimlik = microsoft_oturum.istemci_kaydet(
            {"client_id": ISTEMCI["client_id"]}, self.yol
        )
        self.assertEqual(kimlik, {"client_id": ISTEMCI["client_id"]})
        self.assertEqual(os.stat(self.yol).st_mode & 0o777, 0o600)
        okunan = microsoft_oturum.istemci_yukle(self.yol)
        self.assertEqual(okunan["client_id"], ISTEMCI["client_id"])
        self.assertNotIn("client_secret", okunan)

    def test_gizli_istemci_korunur(self):
        microsoft_oturum.istemci_kaydet(
            {"client_id": "c", "client_secret": "gizli"}, self.yol
        )
        okunan = microsoft_oturum.istemci_yukle(self.yol)
        self.assertEqual(okunan["client_secret"], "gizli")

    def test_clientId_varyanti(self):
        with open(self.yol, "w", encoding="utf-8") as f:
            json.dump({"clientId": "azure-cid"}, f)
        okunan = microsoft_oturum.istemci_yukle(self.yol)
        self.assertEqual(okunan["client_id"], "azure-cid")

    def test_oku_yok(self):
        # Gömülü istemci boşken dosya yokluğu hata verir
        eski = dict(microsoft_oturum.GOMULU_ISTEMCI)
        microsoft_oturum.GOMULU_ISTEMCI["client_id"] = ""
        try:
            with self.assertRaises(microsoft_oturum.OturumHatasi):
                microsoft_oturum.istemci_yukle(
                    os.path.join(self.dizin, "yok.json")
                )
        finally:
            microsoft_oturum.GOMULU_ISTEMCI.update(eski)

    def test_gomulu_istemci_yedek(self):
        # Dosya yoksa gömülü kimlik kullanılır (Azure kaydı gerekmesin)
        eski = dict(microsoft_oturum.GOMULU_ISTEMCI)
        microsoft_oturum.GOMULU_ISTEMCI["client_id"] = "gomulu-cid"
        try:
            okunan = microsoft_oturum.istemci_yukle(
                os.path.join(self.dizin, "yok.json")
            )
            self.assertEqual(okunan["client_id"], "gomulu-cid")
        finally:
            microsoft_oturum.GOMULU_ISTEMCI.update(eski)

    def test_gomulu_thunderbird_kimligi(self):
        # Varsayılan gömülü kimlik Thunderbird'ün genel kimliğidir
        self.assertEqual(
            microsoft_oturum.GOMULU_ISTEMCI["client_id"],
            "9e5f94bc-e8a4-4e73-b8be-63364c29d753",
        )

    def test_kaydet_bos_kimlik(self):
        with self.assertRaises(microsoft_oturum.OturumHatasi):
            microsoft_oturum.istemci_kaydet({}, self.yol)


class TazelemeTest(unittest.TestCase):
    def test_tazele(self):
        gonderilen = {}

        def sahte_post(adres, data=None, timeout=None):
            gonderilen.update(data or {})
            return _yanit({
                "access_token": "yeni-erisim",
                "expires_in": 3600,
                # refresh_token YOK → eski değer korunmalı
            })

        kayit = {"refresh_token": "rt-eski", "access_token": "eski",
                 "sona_erme": 0}
        with mock.patch.object(microsoft_oturum.requests, "post",
                               sahte_post):
            yeni = microsoft_oturum.tazele(kayit, ISTEMCI)
        self.assertEqual(yeni["access_token"], "yeni-erisim")
        self.assertEqual(gonderilen["grant_type"], "refresh_token")
        self.assertEqual(gonderilen["refresh_token"], "rt-eski")
        self.assertEqual(gonderilen["client_id"], ISTEMCI["client_id"])
        # Genel istemcide client_secret GÖNDERİLMEZ
        self.assertNotIn("client_secret", gonderilen)
        # Kapsam geçilmez (Microsoft kapsam korunumu)
        self.assertNotIn("scope", gonderilen)
        self.assertEqual(yeni["refresh_token"], "rt-eski")  # korundu
        self.assertGreater(yeni["sona_erme"], time.time())

    def test_tazele_gizli_istemci(self):
        gonderilen = {}

        def sahte_post(adres, data=None, timeout=None):
            gonderilen.update(data or {})
            return _yanit({"access_token": "y", "expires_in": 600})

        istemci = dict(ISTEMCI, client_secret="gizli")
        with mock.patch.object(microsoft_oturum.requests, "post",
                               sahte_post):
            microsoft_oturum.tazele({"refresh_token": "rt"}, istemci)
        self.assertEqual(gonderilen["client_secret"], "gizli")

    def test_tazele_yeni_refresh(self):
        def sahte_post(adres, data=None, timeout=None):
            return _yanit({
                "access_token": "yeni", "refresh_token": "rt-yeni",
                "expires_in": 1200,
            })

        with mock.patch.object(microsoft_oturum.requests, "post",
                               sahte_post):
            yeni = microsoft_oturum.tazele({"refresh_token": "eski"}, ISTEMCI)
        self.assertEqual(yeni["refresh_token"], "rt-yeni")

    def test_tazele_hata(self):
        def sahte_post(adres, data=None, timeout=None):
            return _yanit({
                "error": "invalid_grant",
                "error_description": "AADSTS50034...",
            }, durum=400)

        with mock.patch.object(microsoft_oturum.requests, "post",
                               sahte_post):
            with self.assertRaises(microsoft_oturum.YetkiHatasi):
                microsoft_oturum.tazele({"refresh_token": "rt"}, ISTEMCI)


class TokenAlTest(unittest.TestCase):
    def test_gecerli_token_aga_gitmez(self):
        kayit = {"access_token": "taze", "sona_erme": time.time() + 3600,
                 "refresh_token": "rt"}
        with mock.patch.object(microsoft_oturum.requests, "post") as sahte:
            self.assertEqual(microsoft_oturum.token_al(kayit, ISTEMCI),
                             "taze")
            sahte.assert_not_called()

    def test_bayat_token_yenilenir(self):
        kayit = {"access_token": "bayat", "sona_erme": time.time() - 10,
                 "refresh_token": "rt"}
        saklanan = []

        def sahte_post(adres, data=None, timeout=None):
            return _yanit({"access_token": "yeni", "expires_in": 3600})

        with mock.patch.object(microsoft_oturum.requests, "post",
                               sahte_post):
            token = microsoft_oturum.token_al(
                kayit, ISTEMCI, tazele_islevi=saklanan.append
            )
        self.assertEqual(token, "yeni")
        self.assertEqual(saklanan and saklanan[0]["access_token"], "yeni")


class YetkilendirTest(unittest.TestCase):
    """Loopback akışı: sahte tarayıcı kodu geri çağırır, token değişimi sahte."""

    def test_akis(self):
        acilan = {}

        def sahte_tarayici(adres):
            acilan["adres"] = adres
            return True

        def sahte_post(adres, data=None, timeout=None):
            self.assertEqual(data["code"], "gelen-kod")
            self.assertEqual(data["code_verifier"], dogrulayici["deger"])
            self.assertEqual(data["redirect_uri"], dogrulayici["yonlendirme"])
            self.assertNotIn("client_secret", data)  # genel istemci
            return _yanit({
                "access_token": "erisim", "refresh_token": "taze",
                "expires_in": 3599,
                "scope": "IMAP.AccessAsUser.All SMTP.Send offline_access",
            })

        dogrulayici = {"deger": "", "yonlendirme": ""}
        gercek = microsoft_oturum._yerel_sunucu

        def sarili_sunucu():
            sunucu, sonuc, olay = gercek()
            port = sunucu.server_address[1]
            dogrulayici["yonlendirme"] = f"http://localhost:{port}"
            return sunucu, sonuc, olay

        gercek_degistir = microsoft_oturum._token_degistir

        def sarili_token(istemci, veri):
            dogrulayici["deger"] = veri.get("code_verifier", "")
            return gercek_degistir(istemci, veri)

        sonuc_kayit = {}

        def is_():
            try:
                sonuc_kayit["kayit"] = microsoft_oturum.yetkilendir(
                    "a@outlook.com", ISTEMCI, beklemek=20
                )
                sonuc_kayit["hata"] = ""
            except Exception as exc:  # noqa: BLE001
                sonuc_kayit["hata"] = str(exc)

        with mock.patch.object(microsoft_oturum.webbrowser, "open_new",
                               sahte_tarayici), \
             mock.patch.object(microsoft_oturum, "_yerel_sunucu",
                               sarili_sunucu), \
             mock.patch.object(microsoft_oturum, "_token_degistir",
                               sarili_token), \
             mock.patch.object(microsoft_oturum.requests, "post",
                               sahte_post):
            is_parcacigi = threading.Thread(target=is_, daemon=True)
            is_parcacigi.start()
            for _ in range(100):
                if acilan.get("adres"):
                    break
                time.sleep(0.05)
            self.assertTrue(acilan.get("adres"), "tarayıcı adresi açılmadı")
            # Yetkilendirme URL'ini doğrula
            self.assertIn("login.microsoftonline.com/consumers/oauth2",
                          acilan["adres"])
            p = urllib.parse.parse_qs(
                urllib.parse.urlparse(acilan["adres"]).query
            )
            self.assertEqual(p["response_type"], ["code"])
            self.assertEqual(p["prompt"], ["select_account"])
            self.assertEqual(p["client_id"], [ISTEMCI["client_id"]])
            kapsam = p["scope"][0]
            self.assertIn("IMAP.AccessAsUser.All", kapsam)
            self.assertIn("SMTP.Send", kapsam)
            self.assertIn("offline_access", kapsam)
            self.assertEqual(p["login_hint"], ["a@outlook.com"])
            self.assertIn("code_challenge", p)
            # Sahte tarayıcı: Microsoft kodu loopback'e GET ile geri çağırır
            yanit = urllib.request.urlopen(
                dogrulayici["yonlendirme"] + "?code=gelen-kod", timeout=10
            )
            self.assertEqual(yanit.status, 200)
            is_parcacigi.join(timeout=25)
        self.assertEqual(sonuc_kayit.get("hata"), "")
        kayit = sonuc_kayit.get("kayit") or {}
        self.assertEqual(kayit.get("access_token"), "erisim")
        self.assertEqual(kayit.get("refresh_token"), "taze")
        self.assertEqual(kayit.get("kullanici"), "a@outlook.com")

    def test_izin_verilmedi(self):
        acilan = {}
        gercek = microsoft_oturum._yerel_sunucu
        sunucu_ref = {}

        def sarili_sunucu():
            s, sonuc, olay = gercek()
            sunucu_ref["port"] = s.server_address[1]
            return s, sonuc, olay

        def sahte_tarayici(adres):
            acilan["adres"] = adres
            return True

        def sahte_post(adres, data=None, timeout=None):  # çağrılmamalı
            raise AssertionError("hata durumunda token istenmemeli")

        sonuc_kayit = {}

        def is_():
            try:
                microsoft_oturum.yetkilendir(
                    "a@outlook.com", ISTEMCI, beklemek=20
                )
                sonuc_kayit["hata"] = ""
            except Exception as exc:  # noqa: BLE001
                sonuc_kayit["hata"] = str(exc)

        with mock.patch.object(microsoft_oturum.webbrowser, "open_new",
                               sahte_tarayici), \
             mock.patch.object(microsoft_oturum, "_yerel_sunucu",
                               sarili_sunucu), \
             mock.patch.object(microsoft_oturum.requests, "post",
                               sahte_post):
            is_parcacigi = threading.Thread(target=is_, daemon=True)
            is_parcacigi.start()
            for _ in range(100):
                if acilan.get("adres"):
                    break
                time.sleep(0.05)
            # Sahte tarayıcı: kullanıcı reddetti — Microsoft hatayı
            # loopback'e error/error_description ile döndürür
            sorgu = urllib.parse.urlencode({
                "error": "access_denied",
                "error_suberror": "user_cancelled",
                "error_description": "Kullanıcı iptal etti",
            })
            yanit = urllib.request.urlopen(
                f"http://localhost:{sunucu_ref['port']}?{sorgu}", timeout=10
            )
            self.assertEqual(yanit.status, 200)
            is_parcacigi.join(timeout=25)
        self.assertIn("İzin verilmedi", sonuc_kayit.get("hata") or "")
        self.assertIn("Kullanıcı iptal etti", sonuc_kayit.get("hata") or "")


class ImapSaglayiciTest(unittest.TestCase):
    """ImapIstemci sağlayıcı seçimi + hata metinleri + güvenlik çıkarımı."""

    def test_saglayici_kayit_onceligi(self):
        istemci = ImapIstemci({
            "kullanici": "a@gmail.com", "saglayici": "microsoft",
        })
        self.assertEqual(istemci._saglayici(), "microsoft")

    def test_saglayici_alan_adindan(self):
        istemci = ImapIstemci({"kullanici": "a@outlook.com.tr"})
        self.assertEqual(istemci._saglayici(), "microsoft")
        istemci = ImapIstemci({"kullanici": "a@gmail.com"})
        self.assertEqual(istemci._saglayici(), "google")

    def test_outlook_hata_metni(self):
        istemci = ImapIstemci({"kullanici": "a@outlook.com"})
        metin = istemci._yetki_hata_metni()
        self.assertIn("Microsoft", metin)
        self.assertIn("OAuth2", metin)
        self.assertNotIn("uygulama parolası kullanılmalı (Google", metin)

    def test_gmail_hata_metni_korunur(self):
        # Eski stil (uygulama parolası) kaldırıldı: hata metni OAuth2'yi
        # gösterir, uygulama parolasını önermez
        istemci = ImapIstemci({"kullanici": "a@gmail.com"})
        metin = istemci._yetki_hata_metni()
        self.assertIn("Gmail", metin)
        self.assertIn("OAuth2", metin)
        self.assertNotIn("uygulama parolası kullanılmalı", metin)

    def test_meb_hata_metni(self):
        # MEB sunucularında hata metni uygulama koduna yönlendirir,
        # Google'a değil
        istemci = ImapIstemci({
            "kullanici": "ad.soyad@meb.gov.tr",
            "gelen_sunucu": "epostagelen.meb.gov.tr",
        })
        metin = istemci._yetki_hata_metni()
        self.assertIn("MEB", metin)
        self.assertIn("uygulama kodu", metin)
        self.assertNotIn("OAuth2", metin)

    def test_smtp_hata_metni(self):
        istemci = ImapIstemci({"kullanici": "a@outlook.com"})
        self.assertIn("SMTP", istemci._smtp_yetki_hata_metni())
        self.assertIn("OAuth2", istemci._smtp_yetki_hata_metni())

    def test_giden_guvenli_587(self):
        # Outlook: IMAP SSL 993 + SMTP STARTTLS 587 → kayıtta giden_guvenli
        # yoksa porttan çıkarılır
        istemci = ImapIstemci({
            "kullanici": "a@outlook.com",
            "gelen_sunucu": "outlook.office365.com",
            "giden_sunucu": "smtp-mail.outlook.com",
            "giden_port": 587,
        })
        self.assertEqual(istemci.guvenli, "ssl")
        self.assertEqual(istemci.giden_guvenli, "starttls")

    def test_giden_guvenli_kayit_onceligi(self):
        istemci = ImapIstemci({
            "kullanici": "a@b.c", "giden_port": 465,
            "giden_guvenli": "starttls",
        })
        self.assertEqual(istemci.giden_guvenli, "starttls")

    def test_gmail_vaylanir_davranis_korunur(self):
        # Gmail kaydında giden_guvenli yoksa SSL 465 davranışı aynı kalmalı
        istemci = ImapIstemci({
            "kullanici": "a@gmail.com", "giden_port": 465,
            "guvenli": "ssl",
        })
        self.assertEqual(istemci.giden_guvenli, "ssl")


class Xoauth2Test(unittest.TestCase):
    """Microsoft IMAP/SMTP XOAUTH2 — mekanizma sağlayıcıdan bağımsızdır."""

    def test_imap_xoauth2(self):
        istemci = ImapIstemci({
            "kullanici": "a@outlook.com", "saglayici": "microsoft",
            "yontem": "oauth2",
            "oauth": {"access_token": "tok", "sona_erme":
                      time.time() + 3600},
        })

        class SahteBaglanti:
            def authenticate(self, mekanizma, geri_cagri):
                self.mekanizma = mekanizma
                self.ham = geri_cagri(b"")

        baglanti = SahteBaglanti()
        istemci._xoauth2_giris(baglanti)
        self.assertEqual(baglanti.mekanizma, "XOAUTH2")
        # imaplib callback'in döndürdüğü veriyi KENDİSİ base64'ler →
        # geri çağrı HAM baytlar döndürmeli (çift kodlama olmamalı)
        ham = baglanti.ham.decode("utf-8")
        self.assertEqual(ham, "user=a@outlook.com\x01auth=Bearer tok\x01\x01")

    def test_smtp_xoauth2_onayli(self):
        istemci = ImapIstemci({
            "kullanici": "a@outlook.com", "saglayici": "microsoft",
            "yontem": "oauth2",
            "oauth": {"access_token": "tok", "sona_erme":
                      time.time() + 3600},
        })

        class SahteSmtp:
            komutlar = []

            def docmd(self, komut, arguman=None):
                self.komutlar.append((komut, arguman))
                if komut == "AUTH":
                    return 235, b"2.7.0 Authentication successful"
                return 250, b"ok"

        sunucu = SahteSmtp()
        istemci._smtp_xoauth2(sunucu)
        komut, arguman = sunucu.komutlar[0]
        self.assertEqual(komut, "AUTH")
        ham = base64.b64decode(arguman.split(" ", 1)[1]).decode("utf-8")
        self.assertEqual(ham, "user=a@outlook.com\x01auth=Bearer tok\x01\x01")

    def test_smtp_xoauth2_reddi(self):
        istemci = ImapIstemci({
            "kullanici": "a@outlook.com", "saglayici": "microsoft",
            "yontem": "oauth2",
            "oauth": {"access_token": "tok", "sona_erme":
                      time.time() + 3600},
        })

        class SahteSmtp:
            def docmd(self, komut, arguman=None):
                if komut == "AUTH":
                    hata = base64.b64encode(
                        b'{"status":"401"}').decode("ascii")
                    return 334, hata.encode("ascii")
                return 535, b"5.7.3 Authentication unsuccessful"

        with self.assertRaises(Exception):
            istemci._smtp_xoauth2(SahteSmtp())


class YenidenDeneTest(unittest.TestCase):
    """Taze OAuth2 token'ında bağlantı yeniden denemesi (izin yayılımı)."""

    def _istemci(self, taze: bool) -> ImapIstemci:
        sona_erme = time.time() + (3500 if taze else 60)
        return ImapIstemci({
            "kullanici": "a@outlook.com", "saglayici": "microsoft",
            "yontem": "oauth2",
            "oauth": {"access_token": "tok", "refresh_token": "r",
                      "sona_erme": sona_erme},
        })

    def test_taze_token_bir_kez_yeniden_dener(self):
        # İlk izin sonrası token IMAP'ta bir kez reddedilebilir; tazeyse
        # bekleyip yeniden denenir, uyarı en sonda gösterilir
        istemci = self._istemci(taze=True)
        cagri = {"n": 0}

        def yeni():
            cagri["n"] += 1
            if cagri["n"] == 1:
                raise EwsYetkiHatasi("ilk deneme reddedildi")
            return "baglanti"

        istemci._yeni_baglanti = yeni
        with mock.patch("postacim.imap.time.sleep") as uyku:
            istemci._baglan()
        self.assertEqual(cagri["n"], 2)
        uyku.assert_called_once()
        self.assertIsNotNone(istemci.imap)

    def test_bayat_token_hemen_firlatir(self):
        # Eski token'da yeniden deneme yok — hata doğrudan yükselir
        istemci = self._istemci(taze=False)
        cagri = {"n": 0}

        def yeni():
            cagri["n"] += 1
            raise EwsYetkiHatasi("red")

        istemci._yeni_baglanti = yeni
        with mock.patch("postacim.imap.time.sleep") as uyku:
            with self.assertRaises(EwsYetkiHatasi):
                istemci._baglan()
        self.assertEqual(cagri["n"], 1)
        uyku.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
