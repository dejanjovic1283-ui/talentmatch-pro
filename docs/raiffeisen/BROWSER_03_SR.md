# Raiffeisen / UPC — browser checkout i Bank Test

Osnova paketa: 2542d19b6abc9c198a109a992e81a13fc65a47e6.
Grana: feat/raiffeisen-ecommerce.

## Šta dodaje ovaj paket

Administratorska stranica Bank Test kreira porudžbinu kroz postojeću prijavu,
a zatim otvara posebnu backend stranicu sa pregledom testnog iznosa i dugmetom
za prelazak na bankin testni checkout. Sva bankarska polja forme dolaze iz
sačuvane serverske porudžbine. Broj kartice i sigurnosni kod unose se na
bankinom gateway-u.

Stranica Bank Test nalazi se u administratorskom delu bočnog menija. Provera
administratorske uloge postoji i na samoj stranici i na API rutama za kreiranje
i čitanje porudžbine. Backend proverava vlasnika porudžbine. Korisnik mora
izričito da potvrdi da koristi bankine testne kartice pre kreiranja zahteva.

Ponovni pokušaj posle greške koristi isti idempotency_key. Osvežavanje statusa
koristi GET i ne kreira novu porudžbinu. Novo testiranje pokreće se zasebnim
dugmetom Start a new test, uz novu potvrdu korišćenja testnih kartica.

## Rute i adrese

| Namena | Metoda | Putanja |
| --- | --- | --- |
| Kreiranje sopstvene testne porudžbine | POST | /billing/raiffeisen/orders |
| Čitanje sopstvenog sačuvanog statusa | GET | /billing/raiffeisen/orders/{order_id} |
| Pregled i slanje potpisane forme | GET | /billing/raiffeisen/checkout/{order_id}?token=... |
| Povratak iz banke | GET ili POST | /billing/raiffeisen/success |
| Povratak iz banke | GET ili POST | /billing/raiffeisen/failure |
| Potpisano serversko obaveštenje banke | POST | /billing/raiffeisen/notify |
| Originalni logotipi | GET | /billing/raiffeisen/assets/{name} |

POST odgovor za porudžbinu sada dodatno sadrži checkout_url. To je kratkotrajni
link sa slučajnim sesijskim podatkom porudžbine. Važi za otvaranje konkretne
checkout forme dok je porudžbina created i u postojećem roku od 15 minuta.
Nije korisnička sesija i ne daje pristup nalogu. GET status ne vraća taj link,
potpis, bankarsku formu ni podatke tokenizovane kartice.

Backend pregled pre formiranja HTML-a proverava identifikator, tajni deo linka,
testno okruženje, trgovca, terminal, status i rok. Istekla porudžbina nema formu
i vraća HTTP 410; obrađena porudžbina dobija neutralnu stranicu bez nove forme.
Sadržaj checkout i povratnih stranica koristi Cache-Control: no-store,
Referrer-Policy: no-referrer i zabranu indeksiranja. Tajni deo linka ne treba
kopirati u tiket ili javni log.

Nakon objavljivanja backenda i uključivanja testne konfiguracije, sledeće
adrese treba podesiti u testnom trgovačkom portalu prema bankinom uputstvu:

| Polje u portalu | Adresa |
| --- | --- |
| SUCCESS_URL | https://api.talentmatchcv.com/billing/raiffeisen/success |
| FAILURE_URL | https://api.talentmatchcv.com/billing/raiffeisen/failure |
| NOTIFY_URL | https://api.talentmatchcv.com/billing/raiffeisen/notify |

Te adrese su pripremljene ovim kodom. Ovaj paket sam ne objavljuje servise niti
menja trgovački portal. Procesor treba da potvrdi učitavanje ranije poslatog
javnog sertifikata pre prihvatnog testiranja.

## Konfiguracija browser adresa

Postojeća Raiffeisen konfiguracija iz ENV_TEST_02.example.txt ostaje osnova.
RAIFFEISEN_TEST_ENABLED podrazumevano ostaje false. Potrebni privatni fajlovi i
ključ za šifrovanje tokena čuvaju se izvan repozitorijuma.

| Servis | Promenljiva | Javno okruženje |
| --- | --- | --- |
| Backend | PUBLIC_API_URL | https://api.talentmatchcv.com |
| Backend | FRONTEND_URL | https://talentmatchcv.com |
| Frontend | BACKEND_URL | https://api.talentmatchcv.com |
| Frontend | PUBLIC_API_URL | https://api.talentmatchcv.com |

Frontend PUBLIC_API_URL koristi BACKEND_URL kao podrazumevanu vrednost. Ako
BACKEND_URL koristi internu Render/Docker adresu, PUBLIC_API_URL mora sadržati
javnu adresu backenda koju može da otvori korisnički pregledač. Na backendu
se koriste postojeći get_public_api_url i get_frontend_url konfiguracioni
helperi, uz strožu proveru da je adresa samo origin bez putanje, korisničkog
imena, upita ili fragmenta. Za javne adrese zahteva se HTTPS; HTTP je dozvoljen
samo za localhost, 127.0.0.1 ili ::1 tokom lokalnog rada. Primer lokalnih adresa
je http://localhost:8000 i http://localhost:8501. Bankino serversko obaveštenje
mora imati adresu dostupnu procesoru; lokalni browser test to ne obezbeđuje.

Frontend proverava da checkout link pokazuje na podešeni javni API origin,
tačnu putanju iste porudžbine i jedan ispravan sesijski parametar. U sesiji
čuva samo minimalni prikaz porudžbine i checkout link, bez celog form_fields
odgovora. Promena prijavljenog vlasnika ili izlazak iz naloga čisti Bank Test
stanje pri sledećem otvaranju te stranice.

## Povratak iz banke i konačni status

SUCCESS_URL i FAILURE_URL daju isti neutralni prikaz: povratak pregledača
nije potvrda naplate. Ove rute ne pristupaju bazi i ne menjaju porudžbinu,
korisnički plan ili Pro pristup. Eventualni OrderID je samo navigacioni podatak;
duplirane ili neispravne vrednosti se ne prenose u frontend link.

Na Bank Test stranici status se dobija kroz autentifikovan API zahtev. Ako
obaveštenje još nije stiglo, status može i dalje biti created; tada treba
osvežiti status. Pozitivan, potpisan NOTIFY sa podudarnim parametrima upisuje
authorized. Po bankinom zahtevu koristi se Delay=1, što znači predautorizaciju.
Realizacija rezervacije je zaseban korak i ovim paketom se ne aktivira Pro.

Backend CSP za ove HTML stranice dozvoljava slanje forme samo na testni
gateway https://ecg.test.upc.ua. Inline stil ima tačno izračunat CSP hash;
JavaScript se ne koristi. Postojeći podrazumevani API i dokumentacioni CSP
ostaju primenjeni na ostale rute.

## Logotipi

Tri PNG fajla preuzeta su neizmenjena iz bankinog paketa. Kombinovani logo
Raiffeisen/Visa/Mastercard/Dina linkovan je ka banci. Visa Secure i Mastercard
Identity Check su odvojeni od grupe prihvaćenih kartica i linkovani na adrese
iz Priloga 1. Njihovi originalni sadržaji proveravaju se SHA-256 vrednostima
u browser testovima. Dostupni su samo nazivi iz eksplicitne liste; rute ne
omogućavaju proizvoljno čitanje fajlova.

## Provere

Provera kompletnog Raiffeisen backend paketa i frontend validatora, iz korena
repozitorijuma uz postojeće backend zavisnosti:

    python -m unittest discover -s backend/tests -p "test_raiffeisen_*.py"

Rezultat pripreme: 114 testova, svi prolaze. Koristi se Python 3.13.5 sa
backend verzijama iz prethodnog paketa. Testovi koriste privremene SQLite baze
i privremene ključeve; ne kontaktiraju banku ni Firebase. Proverene su stvarne
rute na testnoj FastAPI aplikaciji, neizmenjivost Pro pristupa posle lažnih
browser povrataka, rok i vezivanje checkout linka za jednu porudžbinu,
originalni logotipi i ponašanje CSP middleware-a izdvojenog iz main.py.

Frontend testovi zahtevaju odvojeno frontend okruženje sa Streamlit 1.63.0:

    python -m unittest discover -s frontend/tests -p "test_bank_test_ui.py"

Rezultat pripreme: 9 AppTest testova, svi prolaze. Provereni su pristup,
potvrda korišćenja testne kartice, isti ključ pri ponavljanju neuspelog zahteva,
GET osvežavanje, povratni link, promena vlasnika, novi izričit test i odbijanje
nepouzdane checkout adrese. Auth/API odgovori i sporedni UI helperi su simulirani;
ne koriste se pravi nalozi ili mrežni pozivi. To nije bankarsko prihvatno
testiranje niti test produkcionog okruženja.

## Preostali posao

Slede privatna konfiguracija, objavljivanje testne verzije i bankarski prihvatni
scenariji. Potrebno je još proveriti tok na stvarnom PostgreSQL serveru, konačnu
realizaciju rezervacije, tokenizaciju i aktivaciju ponavljajućih naplata,
pretplatnički pristup i TERON fiskalizaciju. Pre javne naplate potrebni su i
kompletni obavezni elementi prodajnog mesta: pravni podaci, RSD cena i uslovi,
potvrde i ostale stavke iz bankine check liste. Ovaj korak dodaje administratorski
testni tok; javni Pricing i postojeći PayPal kod još nisu zamenjeni.

## Tehnička dokumentacija

- Bankina dokumenta: Instrukcije za integraciju Ecommerce rešenja, Prilog 1,
  Shop_Gateway_Interface_Token_eng, notify.php i dostavljeni Logo komplet.
- [UPC API Checkout by the payment page](https://docsecom.atlassian.net/wiki/spaces/DOCEN/pages/49971442/API+Checkout+by+the+payment+page).
- [W3C Content Security Policy](https://www.w3.org/TR/CSP3/).
- [Streamlit AppTest](https://docs.streamlit.io/develop/api-reference/app-testing/st.testing.v1.apptest).
