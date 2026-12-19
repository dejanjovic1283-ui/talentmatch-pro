# Raiffeisen / UPC — protokol, prvi korak integracije

Osnova: commit 56e3fcbaf3838294169175f8e9ca75d863edff00.
Radna grana: feat/raiffeisen-ecommerce.

## Sadržaj

- backend/raiffeisen_gateway.py — potpisivanje forme za plaćanje u RSD i provera
  potpisanih NOTIFY poruka.
- backend/tests/test_raiffeisen_gateway.py — lokalni testovi bez pristupa banci.
- Ovaj dokument — obim i nastavak implementacije.

Modul koristi cryptography==46.0.0, koji je već naveden u backend/requirements.txt.
Nove zavisnosti nisu dodate.

## Implementirano ponašanje

Zahtev koristi isti redosled polja, tačke-zareze, zareze i Base64 zapis kao
dostavljeni bankarski primer. Iznos je pozitivan ceo broj najmanjih jedinica
valute: 100 predstavlja 1,00 RSD. Osnovna valuta je 941, a podrazumevani Delay je
1, prema instrukciji banke. Vreme transakcije prosleđuje pozivalac u formatu
yyMMddHHmmss; budući servis porudžbina mora da sačuva potpuno istu vrednost.

Podrazumevani algoritam prati dostavljene PHP pozive openssl_sign i
openssl_verify bez argumenta algoritma: RSA PKCS#1 v1.5 sa SHA-1. Drugi profil
može se izabrati izričito kroz odvojene parametre checkout_algorithm i
notify_algorithm. Provera ne pokušava rezervne algoritme.

NOTIFY provera koristi javni ključ iz lokalno podešenog sertifikata procesora.
Kontroliše identitet trgovca i terminala, osnovnu valutu, duplirana poznata
polja, format i potpis. Polja novih proširenja koja modul ne koristi zanemaruje.
Token i rok tokena, kada postoje, proveravaju se kao deo proširenog potpisanog
niza. Token i sesijski podatak ne pojavljuju se u prikazu rezultujućeg objekta.

Potvrda obrade je tekstualna poruka sa redovima Parameter=Value. Aplikacija
mora prvo da uporedi poruku sa sačuvanom porudžbinom i pouzdano sačuva rezultat,
pa tek onda potvrdi njenu obradu.

## Provere

Prilikom pripreme: Python 3.12.16, cryptography 46.0.0, 37 uspešnih testova i
0 preskočenih. Obuhvaćeni su bankarski primer niza, provera izmenjenih podataka,
odbijene transakcije, tokenizovane poruke, duplirana polja i nezavisna OpenSSL
provera potpisa u oba smera. Testovi koriste privremene ključeve za testiranje.

Pokretanje iz korena projekta, uz aktivno backend virtuelno okruženje:

    python -m unittest discover -s backend/tests -p test_raiffeisen_gateway.py -v

OpenSSL provera koristi izvršni fajl iz PATH-a ili standardnu Git for Windows
lokaciju. Ako ga nema, samo taj test se označava kao preskočen.

## Granice ovog koraka i nastavak

Ovo je gotov modul protokola, a ne uključena naplata u aplikaciji. Postojeći
provider, API rute, baza, konfiguracija i frontend još nisu promenjeni.
Testiranje bankarskog servera nije obavljeno.

Naredni korak je evidencija porudžbina i povezivanje API ruta sa ovim modulom:
autentifikovani checkout, usklađivanje iznosa/valute/porudžbine, idempotentna
obrada obaveštenja i odvojeni statusi predautorizacije i konačne naplate.
Odgovor TranCode=000 uz Delay=1 nije dokaz konačne naplate i sam ne daje Pro
pristup. Potom slede korisnički interfejs, obnavljanje i otkazivanje pretplate,
fiskalizacija kroz TERON i bankarsko prihvatno testiranje.

Produkcioni podaci i potvrda banke potrebni su pre puštanja stvarne naplate.
Privatni ključevi i pristupni podaci nalaze se izvan repozitorijuma.
U ovom paketu nema ključeva, sertifikata ni pristupnih podataka trgovca.

## Izvori

- Dostavljeni Instrukcije za integraciju Ecommerce rešenja.pdf.
- Dostavljeni Shop_Gateway_Interface_Token_eng.pdf i notify.php.
- [PHP openssl_sign](https://www.php.net/manual/en/function.openssl-sign.php).
- [PHP openssl_verify](https://www.php.net/manual/en/function.openssl-verify.php).
- [UPC Data Signature](https://docsecom.atlassian.net/wiki/spaces/DOCEN/pages/49972029).
