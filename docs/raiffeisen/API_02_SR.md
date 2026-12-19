# Raiffeisen / UPC — evidencija i testne API rute

Osnova paketa: d1f9a88185cdd6bd0ca8c449758a0bb6ebb091fd.
Grana: feat/raiffeisen-ecommerce.

## Obim ovog koraka

Dodati su trajna evidencija porudžbina, događaji obaveštenja i šifrovano čuvanje
tokena kartice. Registracija u main.py povezuje rute sa postojećim get_db i
get_current_admin zavisnostima. Metapodaci novih tabela učitavaju se pre
postojećeg Base.metadata.create_all poziva, tako da će naredni start backenda
dodati tri nove tabele prema postojećem načinu inicijalizacije projekta.

Sve rute ovog koraka koriste testno okruženje procesora. Kreiranje porudžbina i
čitanje statusa zahtevaju postojeću administratorsku prijavu i ograničeni su na
porudžbine prijavljenog korisnika. Bankino obaveštenje nema korisničku prijavu:
proveravaju se njegov potpis i podudaranje sa sačuvanom porudžbinom.

## API

- POST /billing/raiffeisen/orders: JSON telo sadrži samo idempotency_key,
  dužine 16–128 znakova iz skupa slova, cifara, donje crte i crtice.
  Iznos dolazi iz serverske konfiguracije. Novi zapis vraća HTTP 201; ponovno
  slanje istog ključa za istog korisnika vraća isti zapis i HTTP 200.
- GET /billing/raiffeisen/orders/{order_id}: status sopstvene testne porudžbine,
  bez sesijskog podatka, potpisa, polja forme i tokena kartice.
- POST /billing/raiffeisen/notify: application/x-www-form-urlencoded telo,
  najviše 8192 bajta. Posle provere potpisa i uspešnog upisa vraća bankarski
  tekstualni odgovor Parameter=Value.

Odgovor za kreiranje sadrži adresu testnog gateway-a i potpisana form_fields
polja koja sledeći korak korisničkog interfejsa šalje metodom POST. Otvorena
forma važi 15 minuta. Istek te forme ne odbacuje kasnije pristiglo, autentično
obaveštenje o već pokrenutoj transakciji.

Podrazumevani testni iznos je 100 najmanjih jedinica, odnosno 1,00 RSD.
Cenu i uključivanje produkcione pretplate povezujemo u kasnijem koraku.

## Evidencija i ponovljene poruke

RaiffeisenOrder čuva nepromenljive parametre poslatog zahteva. Obaveštenje mora
da odgovara trgovcu, terminalu, iznosu, valuti, vremenu, sesiji i Delay vrednosti.
Nepoznata ili nepodudarna porudžbina dobija odgovor reverse.

RaiffeisenNotifyEvent sprečava ponovnu obradu identičnog verifikovanog događaja.
PostgreSQL koristi zaključavanje reda porudžbine; ograničenja jedinstvenosti
služe i kao granica ponavljanja nakon konkurentnog upisa. Drugi uspešan XID za
istu porudžbinu dobija reverse. Kasnija odbijena poruka ne poništava prethodno
evidentiranu autorizaciju.

RaiffeisenCardToken čuva token pod Fernet enkripcijom, uz zaseban serverski
RAIFFEISEN_TOKEN_ENCRYPTION_KEY. Ključ mora trajno da se čuva uz privatnu
konfiguraciju radi budućeg čitanja tih tokena. API ne vraća tokene kartica.

Upis događaja, statusa i eventualnog tokena obavlja se u istoj transakciji.
Neuspešan upis ne proizvodi potvrdu approve. Greška baze vraća HTTP 503.

## Konfiguracija

Primer promenljivih je u ENV_TEST_02.example.txt. Podrazumevano je
RAIFFEISEN_TEST_ENABLED=false. Privatne putanje i vrednosti podešavamo u
narednom operativnom koraku; primer nije zamena za postojeći .env.

Po objavi odgovarajuće verzije backenda i uključivanju testne konfiguracije,
NOTIFY URL će biti:

    https://api.talentmatchcv.com/billing/raiffeisen/notify

Browser povratne stranice, prikaz forme za plaćanje i podešavanje tih adresa
u trgovačkom portalu slede u narednom koraku.

## Provere i granice

Lokalne provere koriste privremene SQLite baze, privremene ključeve i lažnu
administratorsku zavisnost na zasebnoj testnoj FastAPI aplikaciji. Testovi ne
pokreću main.py, ne pristupaju Firebase-u i ne šalju zahteve banci.
Proveren je i tačan administratorski priključak rutera u izvornom main.py.

Priprema je proverena na Pythonu 3.13.5 sa cryptography 46.0.0,
SQLAlchemy 2.0.44, FastAPI 0.121.1, Pydantic 2.12.3 i HTTPX 0.28.1.
PostgreSQL DDL je kompajliran i proverene su definicije ključeva i ograničenja.
Izvršavanje na PostgreSQL serveru i prihvatno testiranje sa UPC-om još predstoje.

Kompletne lokalne provere oba dosadašnja koraka:

    python -m unittest discover -s backend/tests -p "test_raiffeisen_*.py"

Potvrda predautorizacije ne aktivira Pro. Ovaj korak ne poziva naplatu,
realizaciju rezervisanih sredstava ili automatsko obnavljanje pretplate.
Postojeći PayPal provider i frontend još nisu zamenjeni. Za završetak slede
browser tok, konačna naplata, pretplate, prelazak konfiguracije i fiskalizacija
kroz TERON, a zatim bankarsko testiranje i produkcioni podaci.

## Tehnički izvori

- Dostavljeni Shop_Gateway_Interface_Token_eng.pdf i notify.php.
- [SQLAlchemy Session](https://docs.sqlalchemy.org/en/20/orm/session_basics.html).
- [SQLAlchemy constraints](https://docs.sqlalchemy.org/en/20/core/constraints.html).
- [Fernet, cryptography 46.0.0](https://cryptography.io/en/46.0.0/fernet/).
