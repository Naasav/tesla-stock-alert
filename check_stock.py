"""Surveille le stock Tesla France et envoie un mail quand une
Model Y Premium Grande Autonomie Propulsion neuve apparait."""

import json
import os
import smtplib
import sys
import unicodedata
import urllib.parse
from email.mime.text import MIMEText
from pathlib import Path

import requests

TO = "assoulinenathan@gmail.com"
PAGE = "https://www.tesla.com/fr_FR/inventory/new/my?PaymentType=cash"
API = "https://www.tesla.com/inventory/api/v4/inventory-results"
STATE = Path("state/seen.json")
PRIME_CAP = 47000
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def norm(text):
    text = unicodedata.normalize("NFD", text or "")
    return "".join(c for c in text if unicodedata.category(c) != "Mn").lower()


def is_target(v):
    name = norm(v.get("TrimName"))
    return "grande autonomie" in name and "propulsion" in name and "integrale" not in name


def api_url(offset):
    query = {
        "query": {
            "model": "my",
            "condition": "new",
            "options": {},
            "arrangeby": "Price",
            "order": "asc",
            "market": "FR",
            "language": "fr",
            "super_region": "north america",
            "lng": 5.36,
            "lat": 43.43,
            "zip": "13650",
            "range": 0,
            "region": "FR",
        },
        "offset": offset,
        "count": 50,
        "outsideOffset": 0,
        "outsideSearch": True,
        "isFalconDeliverySelectionEnabled": True,
        "version": "v2",
    }
    return API + "?query=" + urllib.parse.quote(json.dumps(query, separators=(",", ":")))


def collect(get_json):
    results, offset = [], 0
    while True:
        data = get_json(api_url(offset))
        page = data.get("results") or []
        if isinstance(page, dict):
            page = list(page.values())
        results += page
        total = int(data.get("total_matches_found") or 0)
        offset += 50
        if not page or offset >= total or offset >= 500:
            return results


def fetch_with_requests():
    session = requests.Session()
    session.headers.update(
        {"User-Agent": UA, "Accept": "application/json", "Accept-Language": "fr-FR,fr;q=0.9", "Referer": PAGE}
    )

    def get_json(url):
        r = session.get(url, timeout=30)
        r.raise_for_status()
        return r.json()

    return collect(get_json)


def fetch_with_browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
        page = browser.new_context(user_agent=UA, locale="fr-FR").new_page()
        page.goto(PAGE, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(6000)

        def get_json(url):
            return page.evaluate(
                "async (u) => { const r = await fetch(u); if (!r.ok) throw new Error('HTTP ' + r.status); return await r.json(); }",
                url,
            )

        try:
            return collect(get_json)
        finally:
            browser.close()


def send_mail(subject, body):
    user = os.environ["GMAIL_ADDRESS"]
    password = os.environ["GMAIL_APP_PASSWORD"]
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = subject, user, TO
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
        smtp.login(user, password)
        smtp.send_message(msg)


def first(value):
    if isinstance(value, list):
        return value[0] if value else "?"
    return value or "?"


def describe(v):
    price = v.get("InventoryPrice") or v.get("Price") or 0
    total = v.get("TotalPrice") or price
    status = "DEMO" if v.get("IsDemo") else "NEUVE"
    eligible = "oui" if price and price < PRIME_CAP else "NON (prix trop haut)"
    return "\n".join(
        [
            f"{v.get('TrimName')} | {status}",
            f"Couleur : {first(v.get('PAINT'))} | Jantes : {first(v.get('WHEELS'))} | Interieur : {first(v.get('INTERIOR'))}",
            f"Prix : {price} EUR (total affiche {total} EUR) | Remise : {v.get('Discount') or 0} EUR",
            f"Sous 47 000 EUR (prime CEE) : {eligible}",
            f"Kilometrage : {v.get('Odometer') or 0} km",
            f"Lien : https://www.tesla.com/fr_FR/my/order/{v.get('VIN')}?titleStatus=new",
        ]
    )


def main():
    test = os.environ.get("TEST_MODE", "").lower() == "true"
    state = {"seen": [], "failures": 0, "warned": False}
    if STATE.exists():
        state.update(json.loads(STATE.read_text()))

    if test:
        send_mail("[Tesla stock] Mail de test", "L'envoi fonctionne. Le stock sera verifie toutes les 30 minutes.")
        print("Mail de test envoye.")

    vehicles, errors = None, []
    for fetch in (fetch_with_requests, fetch_with_browser):
        try:
            vehicles = fetch()
            print(f"{fetch.__name__} : {len(vehicles)} vehicules lus")
            break
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{fetch.__name__}: {exc}")
            print(f"Echec {fetch.__name__} : {exc}")

    if vehicles is None:
        state["failures"] += 1
        if state["failures"] >= 5 and not state["warned"]:
            send_mail(
                "[Tesla stock] Surveillance bloquee",
                "Tesla bloque les verifications depuis 5 essais d'affilee.\n\n" + "\n".join(errors),
            )
            state["warned"] = True
    else:
        state["failures"], state["warned"] = 0, False
        trims = sorted({str(v.get("TrimName")) for v in vehicles})
        print("Versions en stock :", ", ".join(trims) or "aucune")
        targets = [v for v in vehicles if is_target(v)]
        new = [v for v in targets if v.get("VIN") not in state["seen"]]
        print(f"Cibles : {len(targets)}, nouvelles : {len(new)}")
        if new:
            eligible = any((v.get("InventoryPrice") or v.get("Price") or 0) < PRIME_CAP for v in new)
            tag = "ELIGIBLE PRIME" if eligible else "hors prime"
            send_mail(
                f"[Tesla stock] {len(new)} Premium GA Propulsion dispo ({tag})",
                "\n\n".join(describe(v) for v in new),
            )
            state["seen"] = list(dict.fromkeys(state["seen"] + [v.get("VIN") for v in new]))[-500:]

    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(state))
    return 0


if __name__ == "__main__":
    sys.exit(main())
