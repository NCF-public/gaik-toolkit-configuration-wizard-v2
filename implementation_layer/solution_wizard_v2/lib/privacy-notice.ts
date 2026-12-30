import type { Locale } from "@/lib/i18n";

/**
 * The privacy notice (GDPR Art. 13). The deploying organisation is the
 * controller, so its name, contact and legal basis come from the deployment.
 * Until they are set the page says it is a draft and shows no invented details.
 * The sections have the names and order of the toolkit demo's notice.
 */
export type PrivacySection = { heading: string; text?: string; items?: string[] };

export type PrivacyNotice = {
  title: string;
  draftNote: string | null;
  sections: PrivacySection[];
  back: string;
};

/** Shown while the notice is a draft. Raise it when the text changes. */
export const DRAFT_VERSION = "0.9";

type Env = Record<string, string | undefined>;

const setting = (env: Env, name: string) => env[name]?.trim() || null;

const PENDING: Record<Locale, string> = {
  en: "To be confirmed by the organisation running this service.",
  fi: "Palvelua ylläpitävä organisaatio vahvistaa tämän.",
};

/**
 * The GAIK project's own details, the same as in the notice of its toolkit demo.
 * Shown only where the project runs the service (WIZARD_PRIVACY_OPERATOR=gaik):
 * any other organisation is the controller of its own installation. The legal
 * basis is not here, so the notice stays a draft until it is set.
 */
const GAIK_PROJECT: Record<Locale, { controller: string; contact: string; officer: string }> = {
  en: {
    controller:
      "Haaga-Helia University of Applied Sciences Ltd (business ID 2029188-8), Ratapihantie 13, 00520 Helsinki, Finland, which leads the GAIK project",
    contact:
      "Anne Wuokko, project manager, anne.wuokko@haaga-helia.fi, and Dmitry Kudryavtsev, research and development, dmitry.kudryavtsev@haaga-helia.fi, or gaik.ai/contact-info",
    officer: "dpo@haaga-helia.fi, who also handles requests to use the rights listed below",
  },
  fi: {
    controller:
      "Haaga-Helia ammattikorkeakoulu Oy (Y-tunnus 2029188-8), Ratapihantie 13, 00520 Helsinki, joka johtaa GAIK-hanketta",
    contact:
      "Anne Wuokko, projektipäällikkö, anne.wuokko@haaga-helia.fi, ja Dmitry Kudryavtsev, tutkimus ja kehitys, dmitry.kudryavtsev@haaga-helia.fi, tai gaik.ai/contact-info",
    officer: "dpo@haaga-helia.fi, joka käsittelee myös alla lueteltuja oikeuksia koskevat pyynnöt",
  },
};

/** The paragraph on the upload content check. Always shown, worded for when
 * the check is in use: a page that asked the api first could time out and
 * leave it out. */
const CONTENT_CHECK: Record<Locale, PrivacySection> = {
  en: {
    heading: "Checking uploaded files",
    text: "When the check is in use, images and the text of documents you upload are checked automatically for harmful content (hate, sexual content, violence and self-harm) with Azure AI Content Safety. The organisation running this service confirms the region where the files are processed. The file's content is sent to the service for classification only and is not kept by the check. When a file is refused, a record of the refusal is kept without the file's content: your user id, the session and case ids, the file's type, size and checksum, the category and level, the time, and your note if you ask for a review. The record is removed with the session, and after 90 days at most. If you ask for a person to review a refused file, an admin of the organisation can see your email address and note, and open the file you attach. The file is kept for at most 14 days and removed when the admin decides. An admin can also turn the check off.",
  },
  fi: {
    heading: "Ladattujen tiedostojen tarkistus",
    text: "Kun tarkistus on käytössä, lataamasi kuvat ja asiakirjojen teksti tarkistetaan automaattisesti haitallisen sisällön (vihapuhe, seksuaalinen sisältö, väkivalta ja itsensä vahingoittaminen) varalta Azure AI Content Safety -palvelulla. Palvelua ylläpitävä organisaatio vahvistaa, millä alueella tiedostot käsitellään. Tiedoston sisältö lähetetään palveluun vain luokittelua varten, eikä tarkistus säilytä sitä. Kun tiedosto hylätään, hylkäyksestä säilytetään merkintä ilman tiedoston sisältöä: käyttäjätunnuksesi, session ja tapauksen tunnukset, tiedoston tyyppi, koko ja tarkistussumma, luokka ja taso, aika sekä viestisi, jos pyydät tarkistusta. Merkintä poistetaan session mukana ja viimeistään 90 päivän kuluttua. Jos pyydät, että ihminen tarkistaa hylätyn tiedoston, organisaation ylläpitäjä näkee sähköpostiosoitteesi ja viestisi ja voi avata liittämäsi tiedoston. Tiedosto säilytetään enintään 14 päivää ja poistetaan, kun ylläpitäjä on päättänyt asian. Ylläpitäjä voi myös ottaa tarkistuksen pois käytöstä.",
  },
};

export function privacyNotice(locale: Locale, env: Env = process.env): PrivacyNotice {
  const known = setting(env, "WIZARD_PRIVACY_OPERATOR") === "gaik" ? GAIK_PROJECT[locale] : null;
  const controller = setting(env, "WIZARD_PRIVACY_CONTROLLER") ?? known?.controller;
  const contact = setting(env, "WIZARD_PRIVACY_CONTACT") ?? known?.contact;
  const officer = setting(env, "WIZARD_PRIVACY_DPO") ?? known?.officer;
  const legalBasis = setting(env, "WIZARD_PRIVACY_LEGAL_BASIS");
  const complete = Boolean(controller && contact && legalBasis);
  const pending = PENDING[locale];
  const contacts = (controllerLabel: string, contactLabel: string, officerLabel: string) => [
    `${controllerLabel}: ${controller ?? pending}`,
    `${contactLabel}: ${contact ?? pending}`,
    ...(officer ? [`${officerLabel}: ${officer}`] : []),
  ];

  if (locale === "en") {
    return {
      title: "Privacy notice",
      back: "Back",
      draftNote: complete
        ? null
        : `Version ${DRAFT_VERSION}, not final. The organisation running this service confirms the missing details before production use.`,
      sections: [
        {
          heading: "Controller and legal basis",
          text: `The data is used to design and test your solution. Usage data you allowed to be stored is also used to monitor and improve the service. Audit records are kept so that it can be shown afterwards who approved or changed what. Legal basis: ${legalBasis ?? pending}`,
          items: contacts("Controller", "Contact", "Data protection officer"),
        },
        {
          heading: "Account details and feedback",
          items: [
            "Your account email address",
            "Your usage tier and, if an admin gave them, an approver mark and a cost cap; your choice of model; and how much you have used, as amounts",
            "A rating you give a test run, if you allowed storing: the thumb up or down and your comment, with phone numbers and e-mail addresses removed, tied to the session and its blueprint version",
          ],
        },
        {
          heading: "Uploads and inputs",
          text: "Do not upload personal data or confidential documents unless they are needed. Use synthetic or anonymised material where you can.",
          items: [
            "Chat messages and use case descriptions",
            "Documents and cases you upload",
            "Recordings you give to a test run or a case, and the text made from them. A recording can hold other people's personal data, such as their voice and what they say: make sure you have the right to use it",
            "Generated packages and run results",
          ],
        },
        CONTENT_CHECK.en,
        {
          heading: "AI model and processing services",
          text: "You talk to an AI assistant, and its answers and drafts are generated by AI. Your messages and documents are sent to the AI model provider configured for this service. If your usage tier allows it and you add your own API key of a model provider in the account menu, the assistant's model calls go to that provider instead, under your own account and its terms, outside the service's data processing agreement. They carry the session's earlier messages too, and the documents the assistant reads. Schema generation and the PoC's test runs, apart from recordings, still use the provider configured for this service. The key is kept encrypted in your browser only, and the service does not save it. If the organisation has turned on web search and your usage tier allows it, the assistant can also search the web for current public facts. The search query goes to the model provider's search service; the assistant is told to write it in general terms, without personal data or what your messages and documents hold. When a test run or a case includes a recording, it is sent to a transcription service to be turned into text. You choose the service in the PoC tab among those the organisation allows, and see there whether the audio is processed in the organisation's own environment or in an external service. Until you choose, the organisation's default is used, if it has one. The choice covers the recording only: the finished text can be sent to the AI model provider in later steps, for example to correct the text or to pick data from it. After a test run the assistant reads the run's log and results, which can include the recording's text; they go to the provider the assistant's calls use, on your own API key to the provider you chose, also when the audio was processed in the organisation's own environment. The service makes no automated decisions about you.",
        },
        {
          heading: "Logs, audit records and usage data",
          items: [
            "Technical logs",
            "Audit records, kept whatever you answer when the session's chat asks about storing: for each approval decision and each stored input file, who acted (your user id), in which session, the step and the approval status, the file's type and size, and the code of a refusal; and of the use of your account: a session started or removed, what a turn cost, a usage limit reached and a refused request. Never the text of messages, file names or file content. In the monitoring system the user id and the session id are pseudonymised. A session whose question did not yet mention audit records is not named in them: its approval decisions and input files are not recorded, and the records of the account's use leave the session out",
            "Usage data for monitoring the service, if you allow it when the session's chat asks: durations, token counts, costs and step statuses, and the text of your chat messages and the wizard's replies, under a pseudonymised session id. Where the question says so, also the AI model's summaries of its own reasoning, which can repeat things from your messages and files. A session whose question did not yet mention the text is stored without it",
            "The content of the session's files, if you allowed storing and the question said so: text files you upload, the blueprint you approved, the package, the logs and results of test runs, the PoC's answers, and what a reviewer decided on them: the approved record, the fields changed and the reviewer's role and comment. The names of the files are stored with it. Keys and passwords, phone numbers, e-mail addresses and personal identity codes are removed where they are recognised; names and other personal data stay as they are. The content of a PDF, an image or a recording is not stored in the monitoring system, but what the PoC read from it can be in its answers. If the question did not mention files, only their type and size, for some files a checksum, and how many fields a reviewer changed are stored",
          ],
        },
        {
          heading: "Recipients and location",
          text: "An admin of the organisation sees your email address, your usage tier, how much you have used and the names of your sessions, and not your messages, apart from the cases below. If the organisation requires a second person's approval, an approver can read a session you send for approval, its messages included, until it is approved or changed. When nobody but you can approve it, an admin can read it in the same way to decide it, and must write down why. The application and its data run on CSC's Rahti service in Finland. Sign-in goes through the sign-in service configured for this service, which keeps your account email address; its location is confirmed by the organisation running this service. Model calls go to the provider configured for this service, which processes them under a data processing agreement. A recording goes to the transcription service chosen for the session; the organisation running this service confirms the provider and region of each external one and how long it keeps the audio. A web search's query goes to the search service of the provider the assistant's calls go to. On your own API key the assistant's calls go to the provider you chose, under your agreement with it and not the service's; schema generation and the PoC's test runs, apart from recordings, stay with the service's provider. The region of the model service is confirmed by the organisation running this service. Usage data you allowed to be stored, and the audit records, are kept in the service's monitoring system, which also runs on CSC's Rahti. The people the organisation has given access to the monitoring system can read what is stored there: also the text of your messages and the wizard's replies, the AI model's summaries of its own reasoning, the content of the session's files with a reviewer's decisions and comments, and your comments on test runs, where you allowed storing them.",
        },
        {
          heading: "How long data is kept",
          text: "A session and its files are removed in the nightly clean-up once nobody has changed the session for 90 days; a chat message, a gate decision or an edit counts as a change, opening the session does not. Before that you can download the session's data from the session list. Finished sandbox runs and their logs are removed from the cluster after one hour. Retention periods for logs are confirmed by the organisation running this service. Usage data stored for monitoring is kept in the monitoring system, apart from the session: removing the session does not remove it, but its session id is pseudonymised and leads to no session once that is removed. Its retention period is confirmed by the organisation running this service. Audit records are kept there the same way, apart from the session and under pseudonymised ids, for a period the organisation running this service confirms. The stored text of messages and replies stays as it was written, and a reply can quote a document you uploaded. Stored summaries of the AI model's reasoning and the stored content of files are kept in the same place. To have the text, the summaries or the content of files removed, use the contact above.",
        },
        {
          heading: "In your browser",
          items: [
            "The sign-in, for as long as it is valid, and your choice of language and layout",
            "Your own API key, if you add one: encrypted, for 30 days at most or until you remove it or sign out",
            "Changes to a blueprint that were not saved: for a day at most, or until you sign out",
            "A message on its way to the wizard and the state of the checks before a test run: in that browser tab, until it is closed",
          ],
        },
        {
          heading: "Your rights",
          items: [
            "You can download the data of your own session, and delete the session, from the session list. Deleting cannot be undone. Usage data already stored for monitoring is not in the download and is not removed with the session; ask about it through the contact above.",
            "You can ask for access to your data, and for it to be corrected, erased, restricted or transferred, and you can object to its processing. Use the contact above.",
            "You can complain to the supervisory authority. In Finland it is the Data Protection Ombudsman.",
          ],
        },
      ],
    };
  }

  return {
    title: "Tietosuojaseloste",
    back: "Takaisin",
    draftNote: complete
      ? null
      : `Versio ${DRAFT_VERSION}, ei lopullinen. Palvelua ylläpitävä organisaatio vahvistaa puuttuvat tiedot ennen tuotantokäyttöä.`,
    sections: [
      {
        heading: "Rekisterinpitäjä ja oikeusperuste",
        text: `Tietoja käytetään ratkaisusi suunnitteluun ja testaamiseen. Käyttötietoja, joiden tallennuksen sallit, käytetään myös palvelun seurantaan ja kehittämiseen. Audit-tapahtumat tallennetaan, jotta jälkikäteen voidaan osoittaa, kuka hyväksyi tai muutti mitä. Oikeusperuste: ${legalBasis ?? pending}`,
        items: contacts("Rekisterinpitäjä", "Yhteystieto", "Tietosuojavastaava"),
      },
      {
        heading: "Tilin tiedot ja palaute",
        items: [
          "Käyttäjätilisi sähköpostiosoite",
          "Käyttötasosi ja adminin mahdollisesti antama hyväksyjämerkki ja kustannuskatto, mallivalintasi sekä käyttösi määrinä",
          "Testiajolle antamasi arvio, jos sallit tallennuksen: peukku ylös tai alas ja kommenttisi, josta puhelinnumerot ja sähköpostiosoitteet on poistettu, liitettynä sessioon ja sen blueprint-versioon",
        ],
      },
      {
        heading: "Ladatut tiedostot ja syötteet",
        text: "Älä lataa henkilötietoja tai luottamuksellisia dokumentteja, ellei se ole tarpeen. Käytä synteettistä tai anonymisoitua aineistoa aina kun voit.",
        items: [
          "Keskusteluviestit ja käyttötapausten kuvaukset",
          "Lataamasi dokumentit ja tapaukset",
          "Äänitteet, jotka annat testiajolle tai tapaukselle, ja niistä tehty teksti. Äänitteessä voi olla muiden ihmisten henkilötietoja, kuten heidän äänensä ja puheensa: varmista, että sinulla on oikeus käyttää sitä",
          "Tuotetut paketit ja ajojen tulokset",
        ],
      },
      CONTENT_CHECK.fi,
      {
        heading: "Tekoälymallit ja käsittelypalvelut",
        text: "Keskustelet tekoälyavustajan kanssa, ja sen vastaukset ja luonnokset ovat tekoälyn tuottamia. Viestisi ja dokumenttisi lähetetään palveluun määritetylle tekoälymallin tarjoajalle. Jos käyttötasosi sallii sen ja lisäät tilivalikosta oman API-avaimen jollekin mallin palveluntarjoajalle, avustajan mallikutsut menevät sen sijaan tälle palveluntarjoajalle omalla tililläsi ja sen ehdoilla, palvelun tietojenkäsittelysopimuksen ulkopuolella. Kutsuissa ovat mukana myös session aiemmat viestit ja dokumentit, joita avustaja lukee. Skeeman luonti ja PoC:n testiajot käyttävät äänitteitä lukuun ottamatta edelleen palveluun määritettyä tarjoajaa. Avain säilyy salattuna vain selaimessasi, eikä palvelu tallenna sitä. Jos organisaatio on ottanut verkkohaun käyttöön ja käyttötasosi sallii sen, avustaja voi myös hakea verkosta ajantasaista julkista tietoa. Hakulause menee mallin tarjoajan hakupalveluun; avustajaa ohjeistetaan kirjoittamaan se yleisellä tasolla, ilman henkilötietoja tai viestiesi ja dokumenttiesi sisältöä. Kun testiajossa tai tapauksessa on äänite, se lähetetään litterointipalveluun, joka muuttaa sen tekstiksi. Valitset palvelun PoC-välilehdellä organisaation sallimista palveluista ja näet siellä, käsitelläänkö ääni organisaation omassa ympäristössä vai ulkoisessa palvelussa. Ennen valintaasi käytetään organisaation oletusta, jos sellainen on. Valinta koskee vain äänitettä: valmis teksti voidaan lähettää tekoälymallin tarjoajalle myöhemmissä vaiheissa, esimerkiksi tekstin korjaamista tai tietojen poimimista varten. Testiajon jälkeen avustaja lukee ajon lokin ja tulokset, joissa voi olla äänitteen teksti; ne menevät tarjoajalle, jota avustajan kutsut käyttävät, omalla API-avaimellasi valitsemallesi palveluntarjoajalle, myös silloin, kun ääni käsiteltiin organisaation omassa ympäristössä. Palvelu ei tee sinua koskevia automaattisia päätöksiä.",
      },
      {
        heading: "Lokit, audit-tapahtumat ja käyttötiedot",
        items: [
          "Tekniset lokit",
          "Audit-tapahtumat, jotka tallennetaan riippumatta siitä, mitä vastaat session chatin tallennuskysymykseen: jokaisesta hyväksyntäpäätöksestä ja tallennetusta syötetiedostosta kuka teki (käyttäjätunnisteesi), missä sessiossa, vaihe ja hyväksynnän tila, tiedoston tyyppi ja koko sekä hylkäyksen koodi; sekä tunnuksesi käytöstä: session aloitus ja poisto, vuoron kustannus, käyttökaton täyttyminen ja hylätty pyyntö. Ei koskaan viestien tekstiä, tiedostonimiä tai tiedostojen sisältöä. Seurantajärjestelmässä käyttäjätunniste ja sessiotunnus ovat pseudonymisoituja. Sessiota, jonka kysymyksessä audit-tapahtumia ei vielä mainittu, ei nimetä niissä: sen hyväksyntäpäätöksiä ja syötetiedostoja ei kirjata, ja tunnuksen käytön tapahtumista sessio jätetään pois",
          "Palvelun seurannan käyttötiedot, jos sallit sen, kun session chat kysyy: kestot, token-määrät, kustannukset ja vaiheiden tilat sekä chat-viestiesi ja wizardin vastausten teksti pseudonymisoidulla sessiotunnuksella. Jos kysymyksessä niin sanotaan, myös tekoälymallin tiivistelmät omasta päättelystään, joissa voi olla tietoja viesteistäsi ja tiedostoistasi. Sessiosta, jonka kysymyksessä tekstiä ei vielä mainittu, tekstiä ei tallenneta",
          "Session tiedostojen sisältö, jos sallit tallennuksen ja kysymyksessä niin sanottiin: lataamasi tekstitiedostot, hyväksymäsi blueprint, paketti, testiajojen lokit ja tulokset, PoC:n vastaukset sekä tarkastajan niistä tekemä päätös: hyväksytty tietue, muutetut kentät sekä tarkastajan rooli ja kommentti. Mukana tallennetaan tiedostojen nimet. Avaimet ja salasanat, puhelinnumerot, sähköpostiosoitteet ja henkilötunnukset poistetaan silloin, kun ne tunnistetaan; nimet ja muut henkilötiedot jäävät sellaisinaan. PDF:n, kuvan tai äänitteen sisältöä ei tallenneta seurantajärjestelmään, mutta PoC:n siitä lukemat tiedot voivat olla sen vastauksissa. Jos kysymyksessä ei mainittu tiedostoja, niistä tallennetaan vain tyyppi ja koko, osasta tarkistussumma sekä se, montako kenttää tarkastaja muutti",
        ],
      },
      {
        heading: "Vastaanottajat ja sijainti",
        text: "Organisaation admin näkee sähköpostiosoitteesi, käyttötasosi, käyttösi määrän ja sessioidesi nimet, mutta ei viestejäsi alla kuvattuja tapauksia lukuun ottamatta. Jos organisaatio vaatii toisen henkilön hyväksynnän, hyväksyjä voi lukea hyväksyttäväksi lähettämäsi session viesteineen, kunnes se on hyväksytty tai muuttunut. Jos kukaan muu kuin sinä ei voi hyväksyä sitä, admin voi lukea sen samalla tavalla ratkaistakseen sen, ja hänen on kirjattava perustelu. Sovellus ja sen data toimivat CSC:n Rahti-palvelussa Suomessa. Kirjautuminen kulkee palveluun määritetyn kirjautumispalvelun kautta, joka säilyttää tilisi sähköpostiosoitteen; sen sijainnin vahvistaa palvelua ylläpitävä organisaatio. Mallikutsut menevät palveluun määritetylle tarjoajalle, joka käsittelee niitä tietojenkäsittelysopimuksen mukaisesti. Äänite menee sessiolle valittuun litterointipalveluun; palvelua ylläpitävä organisaatio vahvistaa kunkin ulkoisen palvelun tarjoajan ja alueen sekä sen, kuinka kauan se säilyttää ääntä. Verkkohaun hakulause menee sen tarjoajan hakupalveluun, jolle avustajan kutsut menevät. Omalla API-avaimellasi avustajan kutsut menevät valitsemallesi palveluntarjoajalle sinun ja sen välisen sopimuksen mukaisesti, ei palvelun; skeeman luonti ja PoC:n testiajot pysyvät äänitteitä lukuun ottamatta palvelun tarjoajalla. Palvelua ylläpitävä organisaatio vahvistaa mallipalvelun alueen. Käyttötiedot, joiden tallennuksen sallit, ja audit-tapahtumat säilytetään palvelun seurantajärjestelmässä, joka toimii myös CSC:n Rahti-palvelussa. Henkilöt, joille organisaatio on antanut pääsyn seurantajärjestelmään, voivat lukea sinne tallennetut tiedot: myös viestiesi ja wizardin vastausten tekstin, tekoälymallin tiivistelmät omasta päättelystään, session tiedostojen sisällön sekä tarkastajan päätökset ja kommentit ja testiajoista antamasi kommentit, jos sallit niiden tallennuksen.",
      },
      {
        heading: "Kuinka kauan tietoja säilytetään",
        text: "Sessio ja sen tiedostot poistetaan yöllisessä siivouksessa, kun sessiota ei ole muutettu 90 päivään; muutokseksi lasketaan chat-viesti, gate-päätös tai muokkaus, pelkkä avaaminen ei. Sitä ennen voit ladata session tiedot session listalta. Valmiit sandbox-ajot ja niiden lokit poistuvat klusterista tunnin kuluttua. Palvelua ylläpitävä organisaatio vahvistaa lokien säilytysajat. Seurantaa varten tallennetut käyttötiedot säilytetään seurantajärjestelmässä erillään sessiosta: session poistaminen ei poista niitä, mutta niiden sessiotunnus on pseudonymisoitu eikä johda mihinkään sessioon, kun sessio on poistettu. Palvelua ylläpitävä organisaatio vahvistaa niiden säilytysajan. Audit-tapahtumat säilytetään samalla tavalla seurantajärjestelmässä, erillään sessiosta ja pseudonymisoiduilla tunnisteilla, palvelua ylläpitävän organisaation vahvistaman ajan. Viestien ja vastausten teksti säilyy sellaisenaan, ja vastaus voi lainata lataamaasi dokumenttia. Tallennetut tekoälymallin päättelyn tiivistelmät ja tiedostojen sisältö säilytetään samassa paikassa. Jos haluat tekstin, tiivistelmät tai tiedostojen sisällön poistettaviksi, käytä yllä olevaa yhteystietoa.",
      },
      {
        heading: "Selaimessasi",
        items: [
          "Kirjautuminen niin kauan kuin se on voimassa sekä valitsemasi kieli ja asettelu",
          "Oma API-avaimesi, jos lisäät sen: salattuna enintään 30 päivää tai kunnes poistat sen tai kirjaudut ulos",
          "Blueprintin muutokset, jotka jäivät tallentamatta: enintään vuorokauden tai kunnes kirjaudut ulos",
          "Wizardille matkalla oleva viesti ja testiajoa edeltävien tarkistusten tila: kyseisessä selaimen välilehdessä, kunnes se suljetaan",
        ],
      },
      {
        heading: "Oikeutesi",
        items: [
          "Voit ladata oman sessiosi tiedot ja poistaa session session listalta. Poistoa ei voi perua. Seurantaa varten jo tallennetut käyttötiedot eivät ole latauksessa eivätkä poistu session mukana; kysy niistä yllä olevan yhteystiedon kautta.",
          "Voit pyytää pääsyä tietoihisi sekä niiden oikaisua, poistamista, käsittelyn rajoittamista tai siirtämistä, ja voit vastustaa käsittelyä. Käytä yllä olevaa yhteystietoa.",
          "Voit tehdä valituksen valvontaviranomaiselle. Suomessa se on tietosuojavaltuutetun toimisto.",
        ],
      },
    ],
  };
}
