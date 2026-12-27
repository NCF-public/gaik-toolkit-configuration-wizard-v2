# Arkkitehtuuri

Solution Wizard vie käyttäjän tarpeen kuvauksesta testattuun kokeiluversioon (PoC). Tämä sivu kertoo, mistä osista se koostuu ja miten osat toimivat yhdessä. Kuvaus pätee jokaiseen asennukseen alustasta riippumatta.

## Osat

```mermaid
flowchart TB
  user["Käyttäjän selain"] --> web["Web-sovellus"]
  user --> signin["Kirjautumispalvelu"]
  web --> api["Wizardin API"]
  api --> db[("Tietokanta")]
  api --> files[("Sessioiden tiedostot")]
  api --> agent["Wizardin agentti"]
  agent --> model["Kielimalli"]
  api --> sandbox["Sandbox"]
  sandbox --> model
  api -.-> aiops["AIOps-valvonta"]
  sandbox -.-> aiops
```

| Osa | Tehtävä |
|---|---|
| Web-sovellus | Käyttöliittymä ja kirjautuminen. Selain on yhteydessä web-sovellukseen ja kirjautumisen aikana kirjautumispalveluun. Selain ei koskaan kutsu API:a, vaan web-sovellus tekee sen palvelimelta. |
| Wizardin API | Sessiot, hyväksynnät, käyttörajat, asetukset ja tiedostot. API päättää, kuka saa tehdä mitä; web-sovellus vain näyttää sen. |
| Wizardin agentti | Käy keskustelun, valitsee GAIK-komponentit ja kirjoittaa suunnitelman (blueprint) ja PoC-paketin. Sillä on käytössään rajattu joukko työkaluja. |
| Sandbox | Ajaa tuotetun PoC:n muusta erillään, jokaisen ajon omassa ympäristössään. |
| Tietokanta | Sessiot, keskustelut, suunnitelman versiot, käyttäjät ja asetukset. |
| Sessioiden tiedostot | Kunkin session syötteet, paketti ja ajojen tulokset. |
| Haittaohjelmatarkistus | Tarkistaa ladatut tiedostot ennen tallennusta. Valinnainen. |
| Sisältötarkistus | Ulkoinen palvelu, joka tarkistaa ladatut kuvat ja asiakirjat haitallisen sisällön varalta ennen tallennusta. Valinnainen. |
| AIOps-valvonta | Lokit, mittarit ja jäljet. Valinnainen: wizard toimii ilman sitä. |

## Session kulku

1. Käyttäjä kuvaa tarpeen, ja agentti kysyy puuttuvat tiedot.
2. **Gate 1:** käyttäjä hyväksyy vaatimukset.
3. **Gate 2:** käyttäjä hyväksyy ratkaisun ja sen komponentit.
4. Agentti rakentaa PoC-paketin, ja se ajetaan sandboxissa.
5. **Gate 3:** käyttäjä hyväksyy PoC:n.
6. **Gate 4:** käyttäjä hyväksyy luovutuksen eli dokumentaation ja käyttöönottopaketin, ja sessio on valmis.

Käyttäjä tai agentti voi avata hyväksytyn gaten uudelleen. Kun Gate 3 on hyväksytty, muutos ratkaisuun tai pakettiin avaa sen gaten itsestään. Admin päättää, tarvitaanko gaten hyväksyntään toinen henkilö.

## Kielimallit

- Admin valitsee tarjoajan ja mallit organisaation asetuksissa, ellei asennus ole lukinnut niitä.
- Valinta koskee agenttia. PoC-ajot käyttävät asennukselle määriteltyä tarjoajaa.
- Käyttötaso määrää, mitä malleja käyttäjä voi valita.

## Mitä asennus tarvitsee

- konttialustan, joka ajaa web-sovelluksen, API:n ja erilliset sandbox-ajot
- PostgreSQL-tietokannan ja pysyvän tallennustilan sessioiden tiedostoille
- kirjautumispalvelun käyttäjille
- yhteyden kielimallin tarjoajaan
