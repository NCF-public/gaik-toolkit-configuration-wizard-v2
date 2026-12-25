// The texts of the transcription services: the admin's page and the choice in
// the PoC tab. Apart from lib/i18n.ts as the settings pages' are.

import type { Locale } from "@/lib/i18n";

export type TranscriptionStrings = {
  tab: string;
  intro: string;
  services: string;
  none: string;
  cloud: string;
  cloudAllowed: string;
  cloudHint: string;
  defaultService: string;
  isDefault: string;
  noDefault: string;
  add: string;
  addTitle: string;
  edit: string;
  remove: string;
  test: string;
  testing: string;
  tests: Record<string, string>;
  name: string;
  address: string;
  addressHint: string;
  key: string;
  keyKeep: string;
  languages: string;
  languagesHint: string;
  processed: string;
  processedAs: Record<"own" | "external", string>;
  noDataKey: string;
  locked: string;
  errors: Record<string, string>;
  /** The PoC tab. */
  title: string;
  where: Record<"own" | "external", string>;
  suits: string;
  suitsAny: string;
  notListed: string;
  reasons: Record<string, string>;
  own: string;
  external: string;
  textLater: string;
  onlyOne: string;
  onlyExternal: string;
  /** An own server is there, but this package was not made for one. */
  packageFirst: string;
  notSetUp: string;
  chooseAgain: string;
  choose: string;
  /** Under a service that is picked but not taken into use yet, and its button. */
  confirmHint: string;
  confirm: string;
  failed: string;
};

export const TRANSCRIPTION_STRINGS: Record<Locale, TranscriptionStrings> = {
  fi: {
    tab: "Litterointi",
    intro:
      "Palvelut, joilla testiajot muuttavat äänitteen tekstiksi. Käyttäjä valitsee niistä PoC-välilehdellä.",
    services: "Omat Whisper-palvelimet",
    none: "Omia palvelimia ei ole lisätty.",
    cloud: "Pilvimalli",
    cloudAllowed: "Pilvimallia saa käyttää",
    cloudHint: "Asennukselle määritetty pilvipalvelun malli. Äänite lähetetään ulkoiseen palveluun.",
    defaultService: "Oletus",
    isDefault: "Oletus",
    noDefault: "Ei oletusta, käyttäjä valitsee",
    add: "Lisää palvelin",
    addTitle: "Uusi palvelin",
    edit: "Muokkaa",
    remove: "Poista",
    test: "Testaa yhteys",
    testing: "Testataan…",
    tests: {
      ok: "Yhteys toimii.",
      unreachable: "Palvelin ei vastannut. Tarkista osoite ja verkkoyhteys.",
      not_listed: "Osoite on sisäverkossa, eikä sitä ole sallittu asennuksessa.",
      refused: "Palvelin ei hyväksynyt avainta.",
      failed: "Palvelin vastasi, mutta litterointi ei onnistunut.",
      answer: "Palvelimen vastausta ei voitu lukea.",
    },
    name: "Nimi käyttäjille",
    address: "Osoite",
    addressHint: "Sisäverkon osoite ja http toimivat vain, jos ne on sallittu asennuksessa.",
    key: "Avain",
    keyKeep: "Tyhjä: tallennettu avain säilyy. Uusi osoite tarvitsee avaimen uudelleen.",
    languages: "Kielet, joille palvelu sopii",
    languagesHint: "Kielikoodit pilkulla erotettuna, esimerkiksi fi, en. Tyhjä: kaikki kielet.",
    processed: "Missä ääni käsitellään",
    processedAs: { own: "Omassa ympäristössä", external: "Ulkoisessa palvelussa" },
    noDataKey: "Palvelinta ei voi lisätä, koska palvelulle ei ole asetettu salausavainta.",
    locked: "Ylläpito on lukinnut nämä asetukset.",
    errors: {
      address: "Tämä ei ole palvelimen osoite.",
      address_http: "http-osoite toimii vain asennuksessa sallitulle palvelimelle. Käytä https-osoitetta.",
      key_needed: "Anna palvelimen avain.",
      name_taken: "Toisella palvelulla on jo tämä nimi.",
      too_many: "Palvelimia on jo enimmäismäärä.",
      languages: "Anna kielet kaksikirjaimisina koodeina, esimerkiksi fi, en.",
      not_found: "Palvelin on jo poistettu.",
    },
    title: "Äänitteen litterointi",
    where: { own: "Omassa ympäristössä", external: "Ulkoisessa palvelussa" },
    suits: "Sopii kielille: {languages}",
    suitsAny: "Kaikki kielet",
    notListed: "Ylläpitäjä ei ole merkinnyt tätä palvelua sopivaksi kielelle: {language}.",
    reasons: {
      external_forbidden: "Ei valittavissa: ratkaisu ei salli ulkoisia malleja.",
      package: "Ei valittavissa: tätä PoC-pakettia ei ole tehty omalle palvelimelle. Pyydä wizardia muuttamaan se.",
      needs_own: "Ei valittavissa: ratkaisu tarvitsee oman Whisper-palvelimen, esimerkiksi puhujien erotteluun.",
    },
    own: "Äänite litteroidaan organisaatiosi omassa ympäristössä, ei ulkoisessa palvelussa.",
    external:
      "Äänite lähetetään ulkoiseen palveluun. Jos siinä on henkilötietoja tai luottamuksellista tietoa, varmista ensin, että palvelua saa käyttää siihen.",
    textLater:
      "Valinta koskee vain äänitettä. Valmis teksti voidaan silti lähettää ulkoiselle mallille myöhemmissä vaiheissa.",
    onlyOne: "Käytössä on vain tämä palvelu. Jos tarvitset toisen, kysy ylläpitäjältä.",
    onlyExternal:
      "Paikallista litterointia ei ole käytössä. Jos äänite ei saa lähteä organisaatiostasi, kysy ylläpitäjältä ennen kuin jatkat.",
    packageFirst:
      "Organisaatiollasi on oma palvelin, mutta tätä PoC-pakettia ei ole tehty sille. Jos äänite ei saa lähteä organisaatiostasi, pyydä wizardia muuttamaan paketti ennen kuin jatkat.",
    notSetUp: "Tälle ratkaisulle sopivaa litterointipalvelua ei ole käytössä. Pyydä ylläpitäjää lisäämään sellainen.",
    chooseAgain: "Valitsemasi litterointipalvelu ei ole enää käytettävissä. Valitse toinen.",
    choose: "Valitse, mikä palvelu litteroi äänitteen.",
    confirmHint: "Valinta tulee voimaan, kun vahvistat sen. Testiajo voi alkaa heti sen jälkeen.",
    confirm: "Käytä tätä palvelua",
    failed: "Valinnan tallennus ei onnistunut. Yritä uudelleen.",
  },
  en: {
    tab: "Transcription",
    intro: "The services that turn a recording into text in test runs. The user picks one of them in the PoC tab.",
    services: "Own Whisper servers",
    none: "No own servers have been added.",
    cloud: "Cloud model",
    cloudAllowed: "The cloud model may be used",
    cloudHint: "The cloud service's model set for this installation. The recording is sent to an external service.",
    defaultService: "Default",
    isDefault: "Default",
    noDefault: "No default, the user chooses",
    add: "Add server",
    addTitle: "New server",
    edit: "Edit",
    remove: "Remove",
    test: "Test connection",
    testing: "Testing…",
    tests: {
      ok: "The connection works.",
      unreachable: "The server did not answer. Check the address and the network connection.",
      not_listed: "The address is on an internal network and the installation does not allow it.",
      refused: "The server did not accept the key.",
      failed: "The server answered, but the transcription failed.",
      answer: "The server's answer could not be read.",
    },
    name: "Name shown to users",
    address: "Address",
    addressHint: "An internal address and http work only when the installation allows them.",
    key: "Key",
    keyKeep: "Empty: the saved key stays. A new address needs its key again.",
    languages: "Languages the service suits",
    languagesHint: "Language codes separated by commas, for example fi, en. Empty: all languages.",
    processed: "Where the audio is processed",
    processedAs: { own: "In our own environment", external: "In an external service" },
    noDataKey: "A server cannot be added, because the service has no encryption key set.",
    locked: "These settings are locked by the deployment.",
    errors: {
      address: "That is not a server's address.",
      address_http: "An http address works only for a server the installation allows. Use https.",
      key_needed: "Give the server's key.",
      name_taken: "Another service already has this name.",
      too_many: "There are already as many servers as allowed.",
      languages: "Give the languages as two-letter codes, for example fi, en.",
      not_found: "The server has already been removed.",
    },
    title: "Transcription of the recording",
    where: { own: "Own environment", external: "External service" },
    suits: "Suits: {languages}",
    suitsAny: "All languages",
    notListed: "Your administrator has not listed this service for: {language}.",
    reasons: {
      external_forbidden: "Not available: the solution allows no external models.",
      package: "Not available: this PoC package was not made for an own server. Ask the wizard to change it.",
      needs_own: "Not available: the solution needs an own Whisper server, for example to tell speakers apart.",
    },
    own: "The recording is transcribed in your organisation's own environment, not in an external service.",
    external:
      "The recording is sent to an external service. If it contains personal or confidential data, check first that the service may be used for it.",
    textLater:
      "This choice covers the recording only. The finished text may still be sent to an external model in later steps.",
    onlyOne: "This is the only service in use. If you need another one, ask your administrator.",
    onlyExternal:
      "Local transcription is not in use. If the recording must not leave your organisation, ask your administrator before you continue.",
    packageFirst:
      "Your organisation has its own server, but this PoC package was not made for it. If the recording must not leave your organisation, ask the wizard to change the package before you continue.",
    notSetUp: "No transcription service in use suits this solution. Ask your administrator to add one.",
    chooseAgain: "The transcription service you chose is no longer available. Choose another one.",
    choose: "Choose which service transcribes the recording.",
    confirmHint: "The choice takes effect when you confirm it. The test run may start right after that.",
    confirm: "Use this service",
    failed: "The choice could not be saved. Try again.",
  },
};
