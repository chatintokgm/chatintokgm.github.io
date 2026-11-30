#!/usr/bin/env python3
"""Tesla Fleet API onboarding for one personal car. Does not send vehicle commands."""
import argparse
import getpass
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DOMAIN = "chatintokgm.github.io"
CALLBACK = f"https://{DOMAIN}/oauth/callback/"
FLEET = "https://fleet-api.prd.eu.vn.cloud.tesla.com"
TOKEN_ENDPOINT = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"
AUTHORIZE_ENDPOINT = "https://auth.tesla.com/oauth2/v3/authorize"
DIR = Path.home() / ".config" / "tesla-lpm"
CLIENT = DIR / "client.json"
PENDING = DIR / "oauth-pending.json"
TOKENS = DIR / "tokens.json"
VEHICLE = DIR / "vehicle.json"

class SetupError(Exception):
    pass

def write_private(path, data):
    DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(DIR, 0o700)
    temp = path.with_name(path.name + "." + secrets.token_hex(6) + ".tmp")
    try:
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf8") as stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        os.chmod(path, 0o600)
    finally:
        temp.unlink(missing_ok=True)

def read_private(path):
    if path.is_symlink():
        raise SetupError("Sembolik baglantili kimlik dosyasi kabul edilmiyor.")
    try:
        value = json.loads(path.read_text(encoding="utf8"))
    except (FileNotFoundError, OSError, ValueError) as exc:
        raise SetupError(f"Dosya okunamiyor: {path.name}; onceki adimi kontrol et.") from exc
    if not isinstance(value, dict):
        raise SetupError("Kimlik dosyasi bicimi gecersiz.")
    return value

def post(url, fields, token=None, json_body=False):
    if not url.startswith("https://"):
        raise SetupError("Yalniz HTTPS baglantisi desteklenir.")
    body = json.dumps(fields).encode() if json_body else urlencode(fields).encode()
    headers = {"Accept": "application/json",
               "Content-Type": "application/json" if json_body else "application/x-www-form-urlencoded",
               "User-Agent": "TeslaLPM-Setup/1"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = Request(url, data=body, headers=headers, method="POST")
    try:
        with urlopen(req, timeout=25) as response:
            status, content = response.status, response.read(131073)
    except HTTPError as exc:
        status, content = exc.code, exc.read(131073)
    except URLError as exc:
        raise SetupError(f"HTTPS baglantisi kurulamadi: {type(exc.reason).__name__}") from exc
    if len(content) > 131072:
        raise SetupError("Tesla yaniti cok buyuk.")
    try:
        result = json.loads(content)
    except ValueError:
        result = {}
    return status, result if isinstance(result, dict) else {}

def check(status, result, stage):
    if not (200 <= status < 300):
        # Never print HTTP response body, authorization codes, or credentials.
        error = result.get("error", "unknown")
        if not isinstance(error, str) or len(error) > 80:
            error = "unknown"
        raise SetupError(f"{stage}: HTTP {status} ({error}); gizli veriler gosterilmedi.")

def credentials():
    value = read_private(CLIENT)
    if not isinstance(value.get("client_id"), str) or not value["client_id"]:
        raise SetupError("Client ID eksik.")
    if not isinstance(value.get("client_secret"), str) or not value["client_secret"]:
        raise SetupError("Client Secret eksik.")
    return value

def configure():
    print("Tesla Developer > LPMController > Ayrintilari Goruntule")
    client_id = input("Client ID: ").strip()
    secret = getpass.getpass("Client Secret (gizli): ").strip()
    if not client_id or not secret:
        raise SetupError("Client ID / Secret bos olamaz.")
    write_private(CLIENT, {"client_id": client_id, "client_secret": secret})
    print("TAMAM: Yalnizca Oracle'daki 600 izinli dosyaya kaydedildi.")
    print("SONRAKI: python3 setup.py register")

def register():
    c = credentials()
    status, data = post(TOKEN_ENDPOINT, {
        "grant_type": "client_credentials",
        "client_id": c["client_id"],
        "client_secret": c["client_secret"],
        "scope": "openid vehicle_cmds",
        "audience": FLEET})
    check(status, data, "Partner token")
    token = data.get("access_token")
    if not isinstance(token, str) or not token:
        raise SetupError("Tesla partner access_token donmedi.")
    status, data = post(FLEET + "/api/1/partner_accounts",
                        {"domain": DOMAIN}, token=token, json_body=True)
    if status == 409:
        print("BILGI: Bu alan adi icin onceden partner kaydi var.")
    else:
        check(status, data, "Partner kaydi")
        print("TAMAM: Tesla EU Fleet API partner kaydi olusturuldu.")
    print("SONRAKI: python3 setup.py auth-start")

def auth_url(client_id, state):
    return AUTHORIZE_ENDPOINT + "?" + urlencode({
        "response_type": "code", "client_id": client_id,
        "redirect_uri": CALLBACK, "scope": "openid offline_access vehicle_cmds vehicle_device_data",
        "state": state, "prompt": "login", "prompt_missing_scopes": "true",
        "require_requested_scopes": "true"})

def auth_start():
    client_id = credentials()["client_id"]
    state = secrets.token_urlsafe(32)
    write_private(PENDING, {"state": state, "created_at": int(time.time())})
    print("Yeni Tesla yetkilendirme adresini tarayicinda ac; ESKI CODE'u kullanma.\n")
    print("Izinler: Araç Komutları (vehicle_cmds) + Araç Bilgileri (vehicle_device_data).")
    print(auth_url(client_id, state))
    print("\nOnaydan sonra CODE ve STATE'i kimseye gondermeden hemen terminale gir.")
    print("Yetki kodu tek kullanimliktir. Her hatali denemeden sonra yeni auth-start yap.")
    print("SONRAKI: python3 setup.py auth-finish")

def auth_finish():
    c, pending = credentials(), read_private(PENDING)
    if time.time() - int(pending.get("created_at", 0)) > 600:
        raise SetupError("Yetkilendirme 10 dakikadan eski; auth-start tekrarla.")
    state = getpass.getpass("Sayfada gorunen STATE: ").strip()
    expected = str(pending.get("state", ""))
    if not state or not secrets.compare_digest(state, expected):
        raise SetupError("STATE eslesmiyor; guvenlik nedeniyle durduruldu.")
    code = getpass.getpass("Sayfada gorunen CODE: ").strip()
    if not code:
        raise SetupError("CODE bos olamaz.")
    status, data = post(TOKEN_ENDPOINT, {
        "grant_type": "authorization_code",
        "client_id": c["client_id"],
        "client_secret": c["client_secret"],
        "code": code, "audience": FLEET,
        "redirect_uri": CALLBACK})
    if status == 400 and data.get("error") == "invalid_auth_code":
        PENDING.unlink(missing_ok=True)
        raise SetupError("Yetki CODE'u gecersiz, kullanilmis veya suresi dolmus. Yeni auth-start yap; eski CODE tekrar denenmez.")
    check(status, data, "OAuth code exchange")
    if not data.get("access_token") or not data.get("refresh_token"):
        raise SetupError("access_token veya refresh_token gelmedi (offline_access kontrol et).")
    if not isinstance(data["access_token"], str) or not isinstance(data["refresh_token"], str):
        raise SetupError("Token yaniti gecersiz.")
    expires = data.get("expires_in")
    write_private(TOKENS, {"access_token": data["access_token"],
                           "refresh_token": data["refresh_token"],
                           "expires_at": int(time.time()) + (expires if isinstance(expires, int) else 0)})
    PENDING.unlink(missing_ok=True)
    print("TAMAM: Tokenlar sadece Oracle sunucusunda kaydedildi.")
    print("SONRAKI: python3 setup.py pair")

def pair():
    read_private(TOKENS)
    print("Tesla mobil uygulamasinda ac ve aracin sanal anahtarini eslestir:")
    print(f"https://www.tesla.com/_ak/{DOMAIN}")
    print("Arac anahtar kartini hazir tut. Bu program araca komut gondermez.")


def get_json(url, token):
    if not url.startswith(FLEET + "/api/1/"):
        raise SetupError("Beklenmeyen Fleet API adresi.")
    req = Request(url, headers={"Authorization": f"Bearer {token}",
                                "Accept": "application/json",
                                "User-Agent": "TeslaLPM-Setup/1"}, method="GET")
    try:
        with urlopen(req, timeout=25) as response:
            status, body = response.status, response.read(131073)
    except HTTPError as exc:
        status, body = exc.code, exc.read(131073)
    except URLError as exc:
        raise SetupError(f"HTTPS baglantisi kurulamadi: {type(exc.reason).__name__}") from exc
    if len(body) > 131072:
        raise SetupError("Tesla yaniti cok buyuk.")
    try:
        data = json.loads(body)
    except ValueError:
        data = {}
    return status, data if isinstance(data, dict) else {}


def user_token():
    data = read_private(TOKENS)
    token = data.get("access_token")
    if not isinstance(token, str) or not token:
        raise SetupError("OAuth access_token dosyada yok.")
    if int(data.get("expires_at", 0)) > int(time.time()) + 120:
        return token
    c = credentials()
    refresh = data.get("refresh_token")
    if not isinstance(refresh, str) or not refresh:
        raise SetupError("Yenileme tokeni eksik. OAuth'u yeniden tamamla.")
    status, response = post(TOKEN_ENDPOINT, {
        "grant_type": "refresh_token",
        "client_id": c["client_id"],
        "refresh_token": refresh})
    check(status, response, "Token refresh")
    newtoken = response.get("access_token")
    if not isinstance(newtoken, str) or not newtoken:
        raise SetupError("Yeni access_token donmedi.")
    newrefresh = response.get("refresh_token", refresh)
    if not isinstance(newrefresh, str) or not newrefresh:
        raise SetupError("Yeni refresh_token gecersiz.")
    lifetime = response.get("expires_in", 0)
    if not isinstance(lifetime, int) or lifetime < 1:
        raise SetupError("Gecersiz token omru.")
    write_private(TOKENS, {
        "access_token": newtoken, "refresh_token": newrefresh,
        "expires_at": int(time.time()) + lifetime})
    return newtoken


def local_teslamate_vin():
    """Read only the VIN from the existing TeslaMate database. Never display it."""
    query = "SELECT vin FROM cars WHERE vin IS NOT NULL ORDER BY id;"
    try:
        p = subprocess.run(
            ["docker", "exec", "teslamate-database-1",
             "psql", "-X", "-U", "teslamate", "-d", "teslamate",
             "-At", "-c", query],
            capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SetupError("TeslaMate veritabanina okunur erisim saglanamadi.") from exc
    if p.returncode != 0:
        raise SetupError("TeslaMate PostgreSQL SELECT islemi basarisiz (hata ayrintisi gizlendi).")
    vins = [line.strip() for line in p.stdout.splitlines() if line.strip()]
    if len(vins) != 1:
        raise SetupError(f"TeslaMate'de tek arac bulunamadi (arac sayisi: {len(vins)}).")
    vin = vins[0]
    if len(vin) != 17 or not vin.isascii() or not vin.isalnum():
        raise SetupError("TeslaMate VIN bicimi gecersiz (VIN ekrana yazilmadi).")
    return vin


def verify():
    """Read-only key pairing check. Vehicle VIN comes from local TeslaMate."""
    # GET /api/1/vehicles needs a broader read scope. Avoid it: the owner
    # granted only vehicle_cmds, and TeslaMate already knows the VIN.
    vin = local_teslamate_vin()
    token = user_token()
    status, response = post(FLEET + "/api/1/vehicles/fleet_status",
                            {"vins": [vin]}, token=token, json_body=True)
    if status == 403 and response.get("error") == "Unauthorized missing scopes":
        raise SetupError("Fleet status da ilave izin istiyor. API ve Kapsamlar ayarlarina bakilmali; otomasyon kapali.")
    check(status, response, "Fleet status")
    info = response.get("response")
    if not isinstance(info, dict):
        raise SetupError("Fleet status beklenen bicimde degil.")
    paired = info.get("key_paired_vins", [])
    unpaired = info.get("unpaired_vins", [])
    if not isinstance(paired, list) or not isinstance(unpaired, list):
        raise SetupError("Key pairing listesi gecersiz.")
    if vin in paired:
        write_private(VEHICLE, {"vin": vin, "paired_verified_at": int(time.time())})
        print("DOGRULANDI: Tesla sanal anahtari aracla eslesmis.")
    elif vin in unpaired:
        VEHICLE.unlink(missing_ok=True)
        print("ESLESMEDI: Tesla Fleet API sanal anahtarin aracla eslesmedigini bildiriyor.")
    else:
        VEHICLE.unlink(missing_ok=True)
        print("BILINMIYOR: Tesla eslesme durumunu net bildirmedi.")
    print("Arac: 1 adet (VIN gizlendi). LPM komut gonderimi hala KAPALI.")
    print("9.50 USD butce korumasi ve arac guvenlik kontrolleri kurulmadan komut yok.")


def status():
    print("CLIENT:", "hazir" if CLIENT.is_file() else "eksik")
    print("OAuth:", "hazir" if TOKENS.is_file() else "eksik")
    print("Sanal anahtar:", "Fleet API uzerinden dogrulandi" if VEHICLE.is_file() else "dogrulanmadi")
    print("Public key:", f"https://{DOMAIN}/.well-known/appspecific/com.tesla.3p.public-key.pem")
    print("Komut gonderimi KAPALI. 9.50 USD butce kapisi henuz etkinlestirilmedi.")

def main():
    parser = argparse.ArgumentParser(description="Tesla LPM kurulum yardimcisi; arac komutu gondermez")
    parser.add_argument("command", choices=("configure", "register", "auth-start", "auth-finish", "pair", "verify", "status"))
    args = parser.parse_args()
    try:
        {"configure": configure, "register": register, "auth-start": auth_start,
         "auth-finish": auth_finish, "pair": pair, "verify": verify, "status": status}[args.command]()
    except (SetupError, KeyboardInterrupt) as exc:
        print(f"HATA: {exc or 'Kullanici tarafindan durduruldu'}", file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
