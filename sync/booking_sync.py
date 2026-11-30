"""Booking.com iCal -> Supabase-varauskalenteri.

Ajetaan GitHub Actionsissa (.github/workflows/booking-sync.yml). Ympäristömuuttujat:
  SUPABASE_URL           projektin osoite
  SUPABASE_SERVICE_KEY   secret- tai service_role-avain (GitHubin salaisuus)
  BOOKING_ICAL           JSON: {"<kohteen id>": "https://ical.booking.com/v1/export?t=...", ...} (GitHubin salaisuus)
  DRY_RUN=1              (valinnainen) vain tulostaa muutokset

Säännöt:
- Booking.com-varaus tunnistetaan iCal-UID:stä (booking_uid-sarake).
- Käsin tehty varaus samoilla päivillä linkitetään (ei kaksoiskappaletta). Jos päällekkäin on vain yksi
  käsin tehty varaus, jolla on sama alku- tai loppupäivä, se linkitetään ja päivät otetaan Booking.comista.
- Muut päällekkäisyydet käsin tehtyjen varausten kanssa raportoidaan, eikä niitä tuoda.
- Yli MAX_NIGHTS yön jaksot ohitetaan (käsin suljettuja päiviä).
- Linkitetyn varauksen päivät päivitetään; nimi, henkilömäärä ja lisätiedot säilyvät.
- Syötteestä kadonnut, ei vielä päättynyt Booking.com-varaus poistetaan (peruttu).
- Jos kohteen syötteen haku epäonnistuu, sen varauksiin ei kosketa.
"""
import datetime as dt
import hashlib
import json
import os
import sys
import urllib.parse
import urllib.request

MAX_NIGHTS = 60


def http(method, url, headers=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def parse_ics(text):
    lines = []
    for raw in text.splitlines():
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    events, cur = [], None
    for line in lines:
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT":
            if cur is not None:
                events.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            key, val = line.split(":", 1)
            cur[key.split(";", 1)[0].upper()] = val.strip()
    out = []
    for e in events:
        s, en = e.get("DTSTART", "")[:8], e.get("DTEND", "")[:8]
        if len(s) != 8 or not s.isdigit():
            continue
        start = f"{s[:4]}-{s[4:6]}-{s[6:]}"
        end = f"{en[:4]}-{en[4:6]}-{en[6:]}" if len(en) == 8 and en.isdigit() else \
            (dt.date.fromisoformat(start) + dt.timedelta(days=1)).isoformat()
        uid = e.get("UID") or f"{start}-{end}"
        out.append({"uid": uid, "start": start, "end": end})
    return out


def plan_blocks(unit, events, docs, today):
    """Kohteet, joiden syöte yhdistää peräkkäiset varaukset yhdeksi jaksoksi ja vaihtaa tunnisteita.
    Olemassa oleviin varauksiin ei kosketa. Lisätään vain varatut yöt, joita kalenterissa ei vielä ole;
    koskemattomat (nimeämättömät) tällä tavalla lisätyt varaukset poistetaan, jos niiden yöt eivät ole enää varattuja."""
    ops, summary = [], []
    D = dt.date.fromisoformat
    mine = [d for d in docs.values() if d["unit"] == unit]
    covered = set()
    for d in mine:
        n = D(d["start_date"])
        while n < D(d["end_date"]):
            covered.add(n)
            n += dt.timedelta(days=1)
    booked = set()
    for ev in events:
        if ev["end"] < today:
            continue
        if (D(ev["end"]) - D(ev["start"])).days > MAX_NIGHTS:
            summary.append(f"Ohitettu pitkä suljettu jakso ({unit}): {ev['start']} – {ev['end']}")
            continue
        n = max(D(ev["start"]), D(today))
        while n < D(ev["end"]):
            booked.add(n)
            n += dt.timedelta(days=1)
    gaps = sorted(booked - covered)
    ranges = []
    for n in gaps:
        if ranges and ranges[-1][1] == n:
            ranges[-1][1] = n + dt.timedelta(days=1)
        else:
            ranges.append([n, n + dt.timedelta(days=1)])
    for s, e in ranges:
        row = {"id": "bcom-" + hashlib.sha1(f"{unit}|{s}|{e}".encode()).hexdigest()[:16], "unit": unit,
               "guest": "Booking.com", "start_date": s.isoformat(), "end_date": e.isoformat(), "party": "",
               "arrival_time": "", "note": "Booking.comissa varattu. Tarkista varauksen tiedot Booking.comista",
               "unsure": True, "source": "booking.com-jakso", "booking_uid": None}
        ops.append(("insert", row["id"], row))
        summary.append(f"Uusi varattu jakso ({unit}): {s} – {e}")
    for d in mine:
        if d.get("source") == "booking.com-jakso" and d["guest"] == "Booking.com" and d["end_date"] > today:
            n, free = max(D(d["start_date"]), D(today)), True
            while n < D(d["end_date"]):
                if n in booked:
                    free = False
                    break
                n += dt.timedelta(days=1)
            if free:
                ops.append(("delete", d["id"], None))
                summary.append(f"Poistettu, ei enää varattu ({unit}): {d['start_date']} – {d['end_date']}")
    return ops, summary


def plan(bookings, feeds, today, block_units=()):
    """bookings: list of db rows; feeds: {unit: [events]} -> (ops, summary)."""
    ops, summary = [], []
    docs = {b["id"]: b for b in bookings}
    by_uid = {b["booking_uid"]: b for b in bookings if b.get("booking_uid")}
    for unit, events in feeds.items():
        if unit in block_units:
            o, s = plan_blocks(unit, events, docs, today)
            ops += o
            summary += s
            continue
        seen = set()
        for ev in events:
            if ev["end"] < today:
                continue
            seen.add(ev["uid"])
            if ev["uid"] in by_uid:
                d = by_uid[ev["uid"]]
                if (d["start_date"], d["end_date"], d["unit"]) != (ev["start"], ev["end"], unit):
                    ops.append(("update", d["id"], {"start_date": ev["start"], "end_date": ev["end"], "unit": unit}))
                    summary.append(f"Päivitetty ({unit}): {ev['start']} – {ev['end']}")
                continue
            nights = (dt.date.fromisoformat(ev["end"]) - dt.date.fromisoformat(ev["start"])).days
            if nights > MAX_NIGHTS:
                summary.append(f"Ohitettu pitkä suljettu jakso ({unit}): {ev['start']} – {ev['end']}")
                continue
            overlaps = [d for d in docs.values() if not d.get("booking_uid") and d["unit"] == unit
                        and d["start_date"] < ev["end"] and d["end_date"] > ev["start"]]
            exact = [d for d in overlaps if (d["start_date"], d["end_date"]) == (ev["start"], ev["end"])]
            edge = [d for d in overlaps if d["start_date"] == ev["start"] or d["end_date"] == ev["end"]]
            match = exact[0] if exact else (edge[0] if len(overlaps) == 1 and edge else None)
            if match:
                patch = {"booking_uid": ev["uid"], "source": "booking.com"}
                if (match["start_date"], match["end_date"]) != (ev["start"], ev["end"]):
                    patch.update({"start_date": ev["start"], "end_date": ev["end"]})
                ops.append(("update", match["id"], patch))
                match["booking_uid"] = ev["uid"]
                summary.append(f"Linkitetty ({unit}): {ev['start']} – {ev['end']}")
                continue
            if overlaps:
                names = ", ".join(f"{d['start_date']} – {d['end_date']}" for d in overlaps)
                summary.append(f"Ristiriita, ei tuotu ({unit}): {ev['start']} – {ev['end']} / {names}")
                continue
            row = {"id": "bcom-" + hashlib.sha1(ev["uid"].encode()).hexdigest()[:16], "unit": unit,
                   "guest": "Booking.com", "start_date": ev["start"], "end_date": ev["end"], "party": "",
                   "arrival_time": "", "note": "Tuotu Booking.comista: täydennä nimi ja henkilömäärä",
                   "unsure": True, "source": "booking.com", "booking_uid": ev["uid"]}
            ops.append(("insert", row["id"], row))
            summary.append(f"Uusi varaus ({unit}): {ev['start']} – {ev['end']}")
        for d in docs.values():
            if (d.get("source") == "booking.com" and d["unit"] == unit and d.get("booking_uid")
                    and d["booking_uid"] not in seen and d["end_date"] >= today):
                ops.append(("delete", d["id"], None))
                summary.append(f"Poistettu, peruttu ({unit}): {d['start_date']} – {d['end_date']}")
    return ops, summary


def main():
    base = os.environ["SUPABASE_URL"].rstrip("/") + "/rest/v1/bookings"
    key = os.environ["SUPABASE_SERVICE_KEY"].strip()
    feeds_cfg = json.loads(os.environ["BOOKING_ICAL"])
    dry = os.environ.get("DRY_RUN") == "1"
    headers = {"apikey": key, "Content-Type": "application/json", "Prefer": "return=minimal"}
    if key.startswith("eyJ"):
        headers["Authorization"] = "Bearer " + key

    bookings = http("GET", base + "?select=*", headers)
    feeds, errors = {}, []
    for unit, url in feeds_cfg.items():
        if not url:
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "calendar-sync/1.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                feeds[unit] = parse_ics(r.read().decode("utf-8", errors="replace"))
        except Exception as exc:
            code = getattr(exc, "code", "")
            errors.append(f"{unit}: syötteen haku epäonnistui ({type(exc).__name__} {code})".strip())

    block_units = {u.strip() for u in os.environ.get("BLOCK_UNITS", "").split(",") if u.strip()}
    today = dt.date.today().isoformat()
    ops, summary = plan(bookings, feeds, today, block_units)
    for line in summary + errors:
        print(line)
    print(f"{len(ops)} muutosta, {len(errors)} virhettä")
    # Julkinen yhteenveto (GitHubin Annotations): vain lukumääriä, ei nimiä eikä päiviä
    for unit in feeds_cfg:
        if unit not in feeds:
            continue
        future = sum(1 for e in feeds[unit] if e["end"] >= today)
        rows = sum(1 for b in bookings if b["unit"] == unit and b["end_date"] >= today)
        tag = f"({unit})"
        n_new = sum(1 for s in summary if s.startswith("Uusi") and tag in s)
        n_conf = sum(1 for s in summary if s.startswith("Ristiriita") and tag in s)
        n_other = sum(1 for s in summary if tag in s) - n_new - n_conf
        print(f"::notice::{unit}: syötteessä {future} tulevaa, kalenterissa {rows} tulevaa, "
              f"uusia {n_new}, ristiriitoja {n_conf}, muita muutoksia {n_other}")
    for e in errors:
        print(f"::warning::{e}")
    if dry:
        return
    for op, doc_id, body in ops:
        q = "?id=eq." + urllib.parse.quote(doc_id)
        if op == "insert":
            http("POST", base, headers, body)
        elif op == "update":
            http("PATCH", base + q, headers, body)
        elif op == "delete":
            http("DELETE", base + q, headers)
    if errors and not feeds:
        sys.exit(1)


def explain(exc):
    """Virheen syy ilman salaisuuksia; näkyy GitHubin Annotations-osiossa."""
    if isinstance(exc, KeyError):
        return f"Salaisuus tai asetus puuttuu: {exc.args[0]}"
    if isinstance(exc, json.JSONDecodeError):
        return "BOOKING_ICAL ei ole kelvollista JSONia (kopioi booking-ical.json kokonaan, aaltosulkeineen)"
    if isinstance(exc, urllib.error.HTTPError):
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        return f"Supabase vastasi {exc.code}: {body}"
    return f"{type(exc).__name__}: {str(exc)[:300]}"


if __name__ == "__main__":
    import urllib.error
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(f"::error::{explain(exc)}")
        sys.exit(1)
