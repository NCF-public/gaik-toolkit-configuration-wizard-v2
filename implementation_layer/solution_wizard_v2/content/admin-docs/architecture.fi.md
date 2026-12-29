# Arkkitehtuuri

Solution Wizard vie käyttäjän tarpeen kuvauksesta testattuun kokeiluversioon (PoC). Tämä sivu kertoo, mistä osista se koostuu ja miten osat toimivat yhdessä. Kaavio näyttää myös, mitä tässä asennuksessa on päällä.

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
