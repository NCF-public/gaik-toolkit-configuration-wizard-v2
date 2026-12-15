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

Wizard lähettää tietonsa vain collectorille. Collector korvaa käyttäjien ja sessioiden tunnisteet avaimellisilla tiivisteillä ja peittää verkko-osoitteet osittain ennen tallennusta.

## Mitä voi seurata

| Aihe | Esimerkkejä | Missä |
|---|---|---|
| Toimivuus | pyyntöjen määrä, virheet, viive, jumittuneet vastaukset | Grafana |
| Kapasiteetti | agentit ja sandbox-ajot suhteessa rajoihin, tallennustila, tietokannan koko | Grafana |
| Kustannus | vastausten, sessioiden ja mallien hinta | Grafana ja MLflow |
| Laatu | valmistuneet sessiot, onnistuneet PoC-ajot, hylätyt gatet | MLflow |
| Tietoturva | torjutut pyynnöt, gatet, poistot, asetusten muutokset | Audit-merkinnät |

Sessioita voi verrata wizardin version, mallin ja päättelytason mukaan.

## Käyttäjän valinta

Wizard kysyy jokaisessa sessiossa, saako sen tietoja tallentaa valvontaan.

| Tieto | Sallittu | Ei sallittu |
|---|---|---|
| Session jäljet | Tallennetaan | Ei tallenneta |
| Viestien ja vastausten teksti | Vain jos asennus on ottanut sen käyttöön ja kysymys kertoi siitä | Ei tallenneta |
| Yleiset mittarit ilman session tunnistetta | Tallennetaan | Tallennetaan |
| Audit-merkinnät ilman mitään sisältöä | Tallennetaan | Tallennetaan |

Admin ei voi ottaa tekstin tallennusta käyttöön asetuksista. Siitä päätetään, kun wizard asennetaan.

## Hälytykset

Valmiit hälytyssäännöt koskevat vastaamatonta API:a, epäonnistuneita vastauksia ja ajoja, lähellä olevia rajoja, täyttyvää tallennustilaa ja haittaohjelmatarkistusta. Hälytykset näkyvät Grafanassa. Jos ne halutaan sähköpostiin tai chattiin, asennukseen lisätään vastaanottaja Alertmanagerissa.

## Organisaation omat tehtävät

- Päättäkää, kuka saa nähdä näkymät, jäljet ja audit-merkinnät.
- Asettakaa lokien ja audit-merkintöjen säilytysajat.
- Sovittakaa hälytysrajat omaan käyttöönne ja nimetkää, kuka niihin reagoi.
- Kun käyttäjä pyytää tietojensa poistoa, poistakaa myös session jäljet.
