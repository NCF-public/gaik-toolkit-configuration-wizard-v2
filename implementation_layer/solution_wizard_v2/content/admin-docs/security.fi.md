# Tietoturva

Miten wizard suojaa käyttäjiä, heidän tietojaan ja ympäristöä, jossa se toimii, ja mikä jää sitä ylläpitävän organisaation tehtäväksi.

## Kirjautuminen ja käyttöoikeudet

- Jokainen käyttäjä kirjautuu. Web-sovellus kutsuu API:a yhteisellä palvelusalaisuudella, ja kun salaisuus on asetettu, API torjuu kutsut ilman sitä.
- Sessio kuuluu käyttäjälleen. Toisen käyttäjän sessio näyttää samalta kuin sessio, jota ei ole.
- Kirjautumispalvelu kertoo, ketkä ovat admineja. Admin hallitsee käyttäjiä, asetuksia ja käyttöä. Käyttö-sivulla näkyvät summat ja sessioiden nimet, ei keskusteluja. Session nimi otetaan käyttäjän ensimmäisen viestin alusta, ellei käyttäjä vaihda nimeä.
- Jos gate vaatii toisen hyväksyjän, hyväksyjäksi merkitty käyttäjä voi lukea session sen odottaessa hyväksyntää.

## Käyttäjien lataamat tiedostot

- Tiedoston tyyppi tarkistetaan sisällöstä, ei vain nimestä.
- Office-dokumentit, joissa on makroja tai ActiveX-ohjaimia, ja PDF-tiedostot, joissa on skriptejä, käynnistystoimintoja tai rich media -sisältöä, torjutaan.
- Kun haittaohjelmatarkistus on käytössä, jokainen tiedosto tarkistetaan. Jos tarkistus ei vastaa, tiedosto torjutaan.
- Kun sisältötarkistus on käytössä, kuvat ja asiakirjat, joissa on vihaa, seksuaalista sisältöä, väkivaltaa tai itsensä vahingoittamista, hylätään ennen tallennusta. Tiedostot lähetetään tarkistuspalveluun, jonka asennus nimeää. Äänitteitä ja videoita ei tarkisteta. Admin voi ottaa tarkistuksen pois asetuksissa, ja muutos jää audit-lokiin.
- Jos ladatussa tiedostossa näyttää olevan henkilötunnuksia, tilinumeroita, maksukortin numeroita, puhelinnumeroita tai sähköpostiosoitteita, siitä kerrotaan käyttäjälle, joka päättää, poistaako tiedoston. Tiedoston lukee wizardin oma palvelin. Nimiä, osoitteita ja kuvien sisältöä ei tunnisteta.
- Käyttäjä voi pyytää hylätyn tiedoston tarkistusta. Tiedosto säilytetään silloin erillään sessioista enintään 14 päivää. Admin näkee sen kohdassa Hylätyt tiedostot ja joko hyväksyy sen kyseiselle käyttäjälle tai pitää sen hylättynä. Automaattinen tarkistus voi erehtyä kumpaankin suuntaan.

## Agentti ja tuotettu koodi

- Agentilla on rajattu joukko työkaluja, ja jokainen kutsu tarkistetaan ennen suoritusta.
- Tiedostojen sisältö on dataa. Se ei anna agentille uusia oikeuksia, mutta ihmisen pitää silti tarkistaa tulos ennen hyväksyntää.
- Verkkohaku on pois päältä, ellei asennus salli sitä (`WIZARD_WEB_SEARCH=1`). Silloin Advanced-tason agentti voi hakea verkosta, ja admin voi kytkeä haun pois. Hakulause lähtee mallin tarjoajan hakupalveluun, ja agentin ohje kieltää laittamasta siihen henkilötietoja tai session tiedostojen sisältöä. Haut lasketaan mitattuihin kutsuihin samoin kuin muut niihin kuuluvat kutsut, kuten skeeman luonti. Sivuja agentti ei avaa itse.
- Tuotettu koodi ajetaan sandboxissa ilman pääkäyttäjän oikeuksia ja aikarajalla. Asennuksen verkkosäännöt rajaavat, mihin ajo saa yhteyden.
- Agentti voi muuttaa koodia testiajon jälkeen. PoC-välilehden seuraava testiajo odottaa silloin, kunnes käyttäjä on nähnyt muutokset ja käynnistää sen. Tämä ei koske muita kohtia, joissa paketin koodia ajetaan, kuten paketin automaattista tarkistusta ja testitapauksia.

## Tallennetut tiedot

| Tieto | Suojaus |
|---|---|
| Keskustelut ja suunnitelmat | Salattu tietokannassa, kun asennuksessa on salausavain |
| Asetuksiin tallennetut mallintarjoajien avaimet | Aina salattu, ei näytetä tallennuksen jälkeen |
| Sessioiden tiedostot | Asennuksen tallennustila suojaa |
| Käyttäjä sessioissa | Tunniste sähköpostiosoitteen sijaan |

- Käyttäjä voi viedä ja poistaa omat sessionsa. Suojattua sessiota ei poisteta.
- Oletussäilytysaika on 90 päivää session viimeisestä muutoksesta. Poisto on erillinen ajastettu työ, joka otetaan käyttöön asennuksessa; ilman sitä mitään ei poisteta automaattisesti.
- Session poisto ei ulotu varmuuskopioihin eikä jo tallennettuihin valvontatietoihin.

## Käyttörajat

Kustannuskatot koskevat sessiota, käyttäjää ja koko asennusta. Lisäksi yhtäaikaisille agenteille, testiajoille ja tiedostoille on rajat. Admin voi laskea asennuksen rajoja mutta ei nostaa niitä. Yksittäiselle käyttäjälle admin voi antaa käyttötasoa korkeamman katon, enintään asennuksen korkeimman käyttäjäkaton.

Kun käyttäjä käyttää omaa API-avaintaan, session ja käyttäjän katot eivät koske agentin vastauksia. Asennuksen katto koskee niitä silti.

## Organisaation omat tehtävät

- Päättäkää, kuka saa tunnuksen, kuka on admin ja kuka hyväksyy gatet.
- Nimetkää, kuka tarkistaa hylätyt tiedostot, ja sopikaa, miten toimitaan, jos tiedosto voi olla laiton: sitä ei kopioida eikä lähetetä eteenpäin.
- Säilyttäkää salausavaimet turvassa myös asennuksen ulkopuolella: ilman niitä tallennettuja tietoja ei voi lukea.
- Ottakaa vanhojen sessioiden poisto käyttöön ja tarkistakaa, että se toimii.
- Ottakaa varmuuskopiot ja testatkaa niiden palautus.
- Kertokaa käyttäjille, mitä tietoja wizardiin saa syöttää, ja sopikaa tietojen käsittelystä mallintarjoajan kanssa.
- Pitäkää asennus ajan tasalla.
- Tarkistakaa tuotettu ratkaisu ennen tuotantokäyttöä. PoC ei ole tuotantojärjestelmä.
