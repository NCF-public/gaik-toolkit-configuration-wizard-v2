# AIOps-valvonta

Valvonta näyttää, toimiiko wizard, mitä se maksaa ja miten sessiot onnistuvat. Se on valinnainen: ilman sitä mitään ei lähetetä, ja wizard toimii samoin.

## Miten tieto kulkee

```mermaid
flowchart TB
  wizard["Wizardin API"] --> collector["OpenTelemetry Collector"]
  collector --> prometheus["Prometheus: mittarit"]
  collector --> store[("Lokit ja audit-merkinnät")]
  collector --> mlflow["MLflow: jäljet"]
  prometheus --> grafana["Grafana: näkymät"]
  store --> grafana
  prometheus --> alerts["Alertmanager: hälytykset"]
```

Wizard lähettää tietonsa vain collectorille. Jäljissä ja lokeissa collector korvaa käyttäjien ja sessioiden tunnisteet avaimellisilla tiivisteillä ja peittää verkko-osoitteet osittain ennen tallennusta. Mittarit eivät kulje tämän vaiheen läpi: luotujen sessioiden määrä lasketaan käyttäjittäin sillä tunnisteella, jota wizard käyttää sähköpostiosoitteen sijaan. Sama tunniste näkyy hälytyksessä, joka kertoo monesta sessiosta lyhyessä ajassa.

## Mitä voi seurata

| Aihe | Esimerkkejä | Missä |
|---|---|---|
| Toimivuus | pyyntöjen määrä, virheet, viive, jumittuneet vastaukset | Grafana |
| Kapasiteetti | agentit ja sandbox-ajot suhteessa rajoihin, tallennustila, tietokannan koko | Grafana |
| Kustannus | kokonaiskulutus ja kattoaan lähellä olevat käyttäjät | Grafana |
| Kustannus tarkemmin | vastausten, sessioiden ja mallien hinta | MLflow |
| Laatu | valmistuneet sessiot, onnistuneet PoC-ajot, hylätyt gatet | MLflow |
| PoC:n laatu | kuinka suuren osan PoC:n vastauksista ja niiden kentistä tarkastaja hyväksyi muuttamatta | MLflow |
| Tietoturva | torjutut pyynnöt, gatet, poistot, asetusten muutokset | Audit-merkinnät |

Sessioita voi verrata wizardin version, mallin ja päättelytason mukaan.

## Käyttäjän valinta

Wizard kysyy jokaisessa sessiossa, saako sen tietoja tallentaa valvontaan.

| Tieto | Sallittu | Ei sallittu |
|---|---|---|
| Session jäljet | Tallennetaan | Ei tallenneta |
| Viestien ja vastausten teksti | Vain jos asennus on ottanut sen käyttöön ja kysymys kertoi siitä | Ei tallenneta |
| Tekoälymallin päättely kokonaan tai tiivistelmänä, jossa voi olla tietoja viesteistä ja tiedostoista | Vain jos asennus on ottanut käyttöön sekä viestien tekstin että päättelyn ja kysymys kertoi siitä | Ei tallenneta |
| Tiedostojen sisältö: testitiedostot, PoC:n vastaukset ja tarkastajan päätös (hyväksytty tietue, muutetut kentät, tarkastajan rooli ja kommentti) | Vain jos asennus on ottanut käyttöön sekä viestien tekstin että tiedostojen sisällön ja kysymys kertoi siitä | Ei tallenneta |
| Näiden tiedostojen tyyppi ja koko sekä testitiedostojen tarkistussumma | Tallennetaan | Ei tallenneta |
| Tarkastajan päätös lukuina: montako kenttää muutettiin | Tallennetaan | Ei tallenneta |
| Mittarit ilman session tunnistetta | Tallennetaan | Tallennetaan |
| Audit-merkinnät ilman viestejä tai tiedostojen sisältöä | Tallennetaan | Tallennetaan |
| API:n varoitukset ja virheet, joista tunnisteet ja sähköpostiosoitteet on poistettu | Tallennetaan | Tallennetaan |

Audit-merkintöihin tallentuvat myös muutettujen asetusten uudet arvot ja adminin perustelu gaten ohitukselle sellaisena kuin admin sen kirjoitti.

Admin ei voi ottaa tekstin tallennusta käyttöön asetuksista. Siitä päätetään, kun wizard asennetaan.

## Hälytykset

Valmiit hälytyssäännöt koskevat vastaamatonta API:a, epäonnistuneita vastauksia ja ajoja, lähellä olevia rajoja, täyttyvää tallennustilaa, haittaohjelmatarkistusta ja sisältötarkistusta: hylätty tiedosto, ylläpitäjää odottava tarkistuspyyntö ja pois päältä oleva tarkistus. Hälytyksessä ei näy tiedoston nimeä eikä sisältöä. Hälytykset näkyvät Grafanassa. Jos ne halutaan sähköpostiin tai chattiin, asennukseen lisätään vastaanottaja Alertmanagerissa.

## Organisaation omat tehtävät

- Päättäkää, kuka saa nähdä näkymät, jäljet ja audit-merkinnät.
- Asettakaa lokien ja audit-merkintöjen säilytysajat.
- Sovittakaa hälytysrajat omaan käyttöönne ja nimetkää, kuka niihin reagoi.
- Kun käyttäjä pyytää tietojensa poistoa, poistakaa session jäljet ennen itse sessiota: jäljet löytyvät session tunnisteella. Audit-merkinnät säilyvät säilytysaikansa loppuun.
