# Varauskalenteri

Majoituskohteiden varauskalenteri. Sivu toimii GitHub Pagesissa, varaukset ja kirjautuminen ovat Supabasessa, ja Booking.com-varaukset haetaan tunnin välein GitHub Actionsilla.

- `index.html`: kalenterisivu (kirjautuminen sähköpostilla ja salasanalla)
- `supabase/schema.sql`: tietokannan taulut ja käyttöoikeudet (vain `members`-taulun käyttäjät näkevät tiedot)
- `sync/booking_sync.py`: Booking.com iCal → Supabase
- `.github/workflows/booking-sync.yml`: ajastus

Salaisuudet (Settings → Secrets and variables → Actions):

- `SUPABASE_SERVICE_KEY`: Supabasen secret- tai service_role-avain
- `BOOKING_ICAL`: JSON, esim. `{"nordica": "https://ical.booking.com/v1/export?t=..."}`
