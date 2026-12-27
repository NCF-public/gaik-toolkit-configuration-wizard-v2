// The texts of usage tiers, the settings pages and a second person's approval,
// apart from lib/i18n.ts as the cases page's are (lib/case-strings.ts).

import type { AdminDoc } from "@/lib/admin-docs";
import type { UsageTier } from "@/lib/wizard-api-client";

type Field = { label: string; hint?: string };

export type TierStrings = {
  tiers: Record<UsageTier, string>;
  admin: string;
  approver: string;
  settings: string;
  tabs: { mine: string; organisation: string; users: string; usage: string; documentation: string };
  documentation: { choose: string; docs: Record<AdminDoc, string> };
  save: string;
  saving: string;
  saved: string;
  failed: string;
  /** Codes wizard_api refuses a change with. "{max}" is the bound. */
  errors: Record<string, string>;
  model: string;
  effort: string;
  /** Before the level, where only the choice is shown. */
  effortShort: string;
  efforts: Record<string, string>;
  effortDefault: string;
  modelDefault: string;
  mine: {
    tier: string;
    startChoice: string;
    liteModel: string;
    ownCap: Field;
    caps: string;
    capUser: string;
    capSession: string;
    noCap: string;
    usage: string;
    usedOf: string;
    usedOnly: string;
    nearCap: string;
    capFull: string;
    /** When the user's usage starts again from zero. */
    resetsOn: string;
    resetsNever: string;
    sessions: string;
    noSessions: string;
    agents: string;
    key: string;
    keyNone: string;
    keyAdd: string;
    keyInUse: string;
    keyNotUsed: string;
    keyChange: string;
    keyUsage: string;
    gateApproval: string;
  };
  org: {
    groups: Record<"gate" | "provider" | "models" | "tiers" | "caps" | "rates" | "security", string>;
    protections: {
      title: string;
      hint: string;
      agent: string;
      agentIn: Record<"pod" | "container" | "api", string>;
      network: string;
      networkTo: Record<"listed" | "public" | "shared", string>;
      malware: string;
      data: string;
    };
    intro: string;
    fields: Record<string, Field>;
    capResets: Record<"weekly" | "monthly" | "quarterly" | "never", string>;
    gateModes: Record<"self" | "second" | "poc", string>;
    fewApprovers: Record<"0" | "1", string>;
    markApprovers: string;
    providers: Record<"deployment" | "anthropic" | "foundry", string>;
    providerKey: string;
    keyStored: string;
    keyMissing: string;
    keyNew: string;
    keySave: string;
    keyRemove: string;
    noDataKey: string;
    modelList: string;
    modelAdd: string;
    modelAddButton: string;
    modelRemove: string;
    forAdvanced: string;
    forNormal: string;
    hasEffort: string;
    noFallback: string;
    on: string;
    off: string;
    locked: string;
    atMost: string;
    noLimit: string;
    units: Record<"eurUser" | "eurSession" | "usdMonth" | "usd" | "percent" | "minute" | "hour" | "count" | "mb", string>;
  };
  users: {
    intro: string;
    inviteTitle: string;
    email: string;
    invite: string;
    inviteNote: string;
    person: string;
    tier: string;
    cap: string;
    capHint: string;
    used: string;
    invited: string;
    unknown: string;
    remove: string;
    removeAsk: string;
    removeYes: string;
    cancel: string;
    approverNoEffect: string;
  };
  usage: {
    deployment: string;
    users: string;
    sessions: string;
    noSessions: string;
    noUsers: string;
    used: string;
    session: string;
    maker: string;
    more: string;
    changeCaps: string;
    private: string;
  };
  approvals: {
    title: string;
    none: string;
    by: string;
    gate: string;
    noApprover: string;
    readOnly: string;
    aiNotice: string;
    send: string;
    sending: string;
    sendNote: string;
    sent: string;
    sentNone: string;
    leaveWaiting: string;
    /** In the history, after an entry that left {n} items undecided. */
    leftUndecided: string;
    waitingItems: string;
    approve: string;
    approving: string;
    overrideTitle: string;
    overrideOwn: string;
    reason: string;
    reasonShort: string;
    override: string;
    changed: string;
    notReady: string;
    gone: string;
    history: string;
    actions: Record<"requested" | "approved" | "overridden", string>;
    someone: string;
    conversation: string;
    user: string;
    wizard: string;
    requirements: string;
    assumptions: string;
    solution: string;
    diagram: string;
    diagramFailed: string;
    fields: string;
    files: string;
    result: string;
    noResult: string;
    empty: string;
    business: Record<"domain" | "currentProcess" | "expectedValue" | "painPoints" | "intendedUsers" | "reviewers", string>;
  };
};

const fi: TierStrings = {
  tiers: { advanced: "Advanced", normal: "Normal", lite: "Lite" },
  admin: "Admin",
  approver: "Hyväksyjä",
  settings: "Asetukset",
  tabs: { mine: "Omat", organisation: "Organisaatio", users: "Käyttäjät", usage: "Käyttö", documentation: "Dokumentaatio" },
  documentation: {
    choose: "Valitse dokumentti",
    docs: { architecture: "Arkkitehtuuri", security: "Tietoturva", aiops: "AIOps-valvonta" },
  },
  save: "Tallenna",
  saving: "Tallennetaan…",
  saved: "Tallennettu.",
  failed: "Tallennus ei onnistunut. Yritä hetken päästä uudelleen.",
  errors: {
    above_bound: "Arvo ylittää ylärajan, joka on {max}.",
    above_cap: "Oma katto voi olla enintään {max}.",
    number: "Anna nollaa suurempi luku.",
    locked: "Ylläpito on lukinnut tämän asetuksen.",
    model_name: "Tämä ei ole mallin nimi.",
    model_in_use: "Malli on oletus- tai varamalli. Vaihda se ensin.",
    not_allowed: "Mallin pitää olla sallittujen mallien listalla.",
    no_data_key: "Avainta ei voi tallentaa, koska palvelulle ei ole asetettu salausavainta.",
    user_exists: "Käyttäjä on jo listalla.",
    choice_not_allowed: "Käyttötasosi ei salli tätä valintaa.",
    email: "Anna sähköpostiosoite.",
    invalid: "Arvo ei kelpaa.",
  },
  model: "Malli",
  effort: "Päättelytaso",
  effortShort: "Päättely",
  efforts: { low: "Matala", medium: "Keskitaso", high: "Korkea", xhigh: "Erittäin korkea", max: "Suurin" },
  effortDefault: "Oletus",
  modelDefault: "Oletusmalli",
  mine: {
    tier: "Käyttötaso",
    startChoice: "Uuden session oletukset",
    liteModel: "Lite-tasolla käytössä on organisaation oletusmalli.",
    ownCap: { label: "Oma kustannuskatto, €", hint: "Tyhjä: organisaation antama katto." },
    caps: "Katot",
    capUser: "Käyttäjä",
    capSession: "Sessio",
    noCap: "ei kattoa",
    usage: "Käyttösi",
    usedOf: "{used} / {cap}",
    usedOnly: "{used}",
    nearCap: "lähellä kattoa",
    capFull: "katto täynnä",
    resetsOn: "nollautuu {date}",
    resetsNever: "ei nollaudu",
    sessions: "Keskeneräiset sessiot",
    noSessions: "Ei keskeneräisiä sessioita.",
    agents: "Käynnissä olevat wizardit",
    key: "Oma Anthropic API -avain",
    keyNone: "Ei avainta",
    keyAdd: "Lisää avain",
    keyInUse: "Käytössä ••••{tail}",
    keyNotUsed: "Tallessa ••••{tail}, ei käytössä tällä käyttötasolla",
    keyChange: "Vaihda tai poista",
    keyUsage: "Omalla avaimella käytetty ei näy tässä eikä kuluta kattoja.",
    gateApproval: "Gaten hyväksyntä",
  },
  org: {
    groups: {
      gate: "Gaten hyväksyntä",
      provider: "Mallin tarjoaja",
      models: "Mallit",
      tiers: "Käyttötasojen katot",
      caps: "Organisaation katot",
      rates: "Käyttörajat",
      security: "Tietoturva",
    },
    protections: {
      title: "Asennuksen suojaukset",
      hint: "Nämä asetetaan asennuksessa, eikä niitä voi muuttaa täällä. Rivi kertoo asetuksen. Se ei todista, että alustan verkko noudattaa sitä.",
      agent: "Agentin eristys",
      agentIn: {
        pod: "Jokaisella sessiolla on oma podi",
        container: "Sessiot jakavat yhden kontin",
        api: "Agentti toimii API:n kontissa",
      },
      network: "Agentin pääsy verkkoon",
      networkTo: {
        listed: "Vain sallitun listan osoitteisiin",
        public: "Kaikkiin julkisiin osoitteisiin (portti 443)",
        shared: "Samat yhteydet kuin API:lla",
      },
      malware: "Tiedostojen virustarkistus",
      data: "Tietokannan sisällön salaus",
    },
    intro: "Tyhjä kenttä palauttaa asennuksen oletuksen.",
    fields: {
      gate_approval: { label: "Kuka hyväksyy gaten" },
      provider: { label: "Tarjoaja", hint: "Viestit ja dokumentit lähetetään valitulle tarjoajalle." },
      provider_resource: { label: "Azure Foundry -resurssi" },
      default_model: { label: "Oletusmalli", hint: "Lite-taso käyttää aina tätä." },
      fallback_model: { label: "Varamalli" },
      agent_effort: { label: "Päättelytason oletus" },
      own_keys: { label: "Oma API-avain Advanced- ja Normal-tasoilla" },
      web_search: {
        label: "Verkkohaku Advanced-tasolla",
        hint: "Wizard voi hakea verkosta ajantasaista tietoa. Hakulause lähtee mallin tarjoajan hakupalveluun. Ei toimi Amazon Bedrockissa. Asennus sallii haun muuttujalla WIZARD_WEB_SEARCH=1; ilman sitä valinta on lukittu pois päältä.",
      },
      content_check: {
        label: "Ladattujen tiedostojen sisältötarkistus",
        hint: "Hylkää kuvat ja asiakirjat, joissa on vihaa, seksuaalista sisältöä, väkivaltaa tai itsensä vahingoittamista. Tiedosto lähetetään tarkistuspalveluun. Pois päältä ladattujen tiedostojen sisältöä ei tarkisteta. Asennus nimeää palvelun muuttujalla WIZARD_CONTENT_SAFETY_ENDPOINT; ilman sitä valinta on lukittu pois päältä.",
      },
      personal_data_check: {
        label: "Varoitus henkilötiedoista",
        hint: "Kertoo käyttäjälle, jos ladatussa tiedostossa näyttää olevan henkilötunnuksia, tilinumeroita, maksukortin numeroita, puhelinnumeroita tai sähköpostiosoitteita. Tiedosto luetaan wizardin omalla palvelimella, eikä sitä hylätä. Nimiä, osoitteita ja kuvien sisältöä ei tunnisteta.",
      },
      user_cap_usd: { label: "Normal ja Lite, käyttäjä" },
      session_cap_usd: { label: "Normal ja Lite, sessio" },
      advanced_user_cap_usd: { label: "Advanced, käyttäjä" },
      advanced_session_cap_usd: { label: "Advanced, sessio" },
      cap_reset: {
        label: "Käyttäjien käyttö nollautuu",
        hint: "Klo 00.00 UTC-aikaa. Jakson vaihtaminen voi nollata käytön heti.",
      },
      cap_reset_weekday: { label: "Nollauspäivä" },
      cap_reset_day: { label: "Nollauspäivä kuukaudessa" },
      deployment_cap_usd: { label: "Koko asennus kuukaudessa" },
      agent_budget_usd: { label: "Yksi wizardin käynnistys" },
      cost_warn_ratio: { label: "Varoitus, kun katosta on käytetty" },
      chat_turns_per_minute: { label: "Chat-viestit" },
      metered_calls_per_hour: { label: "Mitatut kutsut" },
      sessions_per_user: { label: "Keskeneräisiä sessioita" },
      live_agents_per_user: { label: "Käynnissä olevia wizardeja" },
      session_input_mb: { label: "Session tiedostojen enimmäiskoko" },
    },
    capResets: {
      weekly: "Viikoittain",
      monthly: "Kuukausittain",
      quarterly: "Neljännesvuosittain (tammi, huhti, heinä, loka)",
      never: "Ei koskaan",
    },
    gateModes: {
      self: "Tekijä hyväksyy",
      second: "Toinen henkilö hyväksyy",
      poc: "Vain testiajo (Gate 3) vaatii toisen hyväksyjän",
    },
    fewApprovers: {
      "0": "Hyväksyjiä ei vielä ole, joten gatet jäävät odottamaan. Siihen asti admin voi hyväksyä gaten ohituksella ja kirjallisella perustelulla.",
      "1": "Hyväksyjiä on vain 1, eikä hyväksyjä voi hyväksyä oman sessionsa gatea. Admin voi hyväksyä sen ohituksella ja kirjallisella perustelulla.",
    },
    markApprovers: "Merkitse hyväksyjät",
    providers: {
      deployment: "Asennuksen oma tili",
      anthropic: "Anthropic API",
      foundry: "Azure Foundry",
    },
    providerKey: "Tarjoajan avain",
    keyStored: "Avain on tallessa salattuna.",
    keyMissing: "Avainta ei ole tallennettu. Wizard ei vastaa, ennen kuin avain on annettu.",
    keyNew: "Uusi avain",
    keySave: "Tallenna avain",
    keyRemove: "Poista avain",
    noDataKey: "Avainta ei voi tallentaa, koska palvelulle ei ole asetettu salausavainta.",
    modelList: "Sallitut mallit",
    modelAdd: "Mallin nimi tarjoajalla",
    modelAddButton: "Lisää",
    modelRemove: "Poista {model}",
    forAdvanced: "Malli",
    forNormal: "Normal-taso",
    hasEffort: "Päättelytaso",
    noFallback: "Ei varamallia",
    on: "Päällä",
    off: "Pois",
    locked: "Ylläpidon lukitsema",
    atMost: "enintään {max}",
    noLimit: "ei rajaa",
    units: {
      eurUser: "€ / käyttäjä",
      eurSession: "€ / sessio",
      usdMonth: "USD / kk",
      usd: "USD",
      percent: "%",
      minute: "/ min / käyttäjä",
      hour: "/ h / käyttäjä",
      count: "/ käyttäjä",
      mb: "Mt",
    },
  },
  users: {
    intro: "Kirjautumisoikeus annetaan kirjautumispalvelussa, käyttötaso täällä.",
    inviteTitle: "Kutsu käyttäjä",
    email: "Sähköposti",
    invite: "Kutsu",
    inviteNote: "Kutsusta ei lähde sähköpostia.",
    person: "Käyttäjä",
    tier: "Käyttötaso",
    cap: "Oma katto, €",
    capHint: "tason katto {cap}",
    used: "Käytetty",
    invited: "ei vielä kirjautunut",
    unknown: "Tuntematon käyttäjä",
    remove: "Poista listalta",
    removeAsk: "Poistetaanko {email}? Osoite, merkit ja oma avain poistuvat. Sessiot säilyvät.",
    removeYes: "Poista",
    cancel: "Peruuta",
    approverNoEffect: "Hyväksyjämerkki ei vaikuta nyt, koska tekijä hyväksyy gaten itse.",
  },
  usage: {
    deployment: "Koko asennus, {month}",
    users: "Käyttäjät",
    sessions: "Sessiot",
    noSessions: "Ei käyttöä.",
    noUsers: "Ei käyttäjiä.",
    used: "Käytetty",
    session: "Sessio",
    maker: "Tekijä",
    changeCaps: "Muuta kattoja",
    more: "Mukana ovat 200 viimeksi käytettyä sessiota.",
    private: "Näkyvissä ovat käyttömäärät, ei viestejä.",
  },
  approvals: {
    title: "Odottaa hyväksyntääsi",
    none: "Mikään sessio ei odota hyväksyntääsi.",
    by: "Tekijä {name}",
    gate: "Gate {n}: {topic}",
    noApprover: "ei hyväksyjää",
    readOnly: "Näet session, kunnes gate on hyväksytty. Et voi muokata sitä.",
    aiNotice: "Vaatimukset, ratkaisun vaiheet, tulokset ja paketti ovat tekoälyn tuottamia. Tarkista ne ennen hyväksyntää.",
    send: "Lähetä hyväksyttäväksi",
    sending: "Lähetetään…",
    sendNote: "Toinen henkilö hyväksyy tämän gaten ja näkee session siihen asti.",
    sent: "Odottaa toisen henkilön hyväksyntää. Muutos sessioon peruu pyynnön.",
    sentNone: "Organisaatiossa ei ole hyväksyjää tälle gatelle. Pyydä adminia merkitsemään hyväksyjä tai hyväksymään gate ohituksella.",
    leaveWaiting: "Lähetä, vaikka testiajon kohtia on päättämättä",
    leftUndecided: "(Päättämättä jätettyjä testiajon kohtia: {n})",
    waitingItems: "Tekijä jätti päättämättä näin monta testiajon kohtaa: {n}. Ne jäävät testaamatta loppuun.",
    approve: "Hyväksy",
    approving: "Hyväksytään…",
    overrideTitle: "Gatella ei ole hyväksyjää, joten admin voi hyväksyä sen ohituksella.",
    overrideOwn: "Gatella ei ole toista hyväksyjää. Voit adminina hyväksyä sen ohituksella.",
    reason: "Perustelu (menee auditlokiin ja session historiaan)",
    reasonShort: "Kirjoita perustelu, vähintään 5 merkkiä.",
    override: "Hyväksy ohituksella",
    changed: "Sessio muuttui tai gate on jo käsitelty. Lue sivu uudelleen.",
    notReady: "Gatea ei voi vielä hyväksyä, koska sen sisältö on kesken.",
    gone: "Sessio ei enää odota hyväksyntääsi.",
    history: "Hyväksynnät",
    actions: {
      requested: "Gate {n} lähetetty hyväksyttäväksi",
      approved: "Gate {n} hyväksytty: {name}",
      overridden: "Gate {n} hyväksytty ohituksella: {name}. Perustelu: {reason}",
    },
    someone: "poistettu käyttäjä",
    conversation: "Keskustelu",
    user: "Tekijä",
    wizard: "Wizard",
    requirements: "Vaatimukset",
    assumptions: "Oletukset",
    solution: "Vaiheet",
    diagram: "Työnkulku",
    diagramFailed: "Kaaviota ei voitu näyttää.",
    fields: "Tuloksen kentät",
    files: "Paketin tiedostot",
    result: "Testiajon tulos",
    noResult: "Testiajosta ei ole tulosta.",
    empty: "Ei tietoa.",
    business: {
      domain: "Toimiala",
      currentProcess: "Nykyinen prosessi",
      expectedValue: "Odotettu hyöty",
      painPoints: "Ongelmat",
      intendedUsers: "Käyttäjät",
      reviewers: "Tarkastajat",
    },
  },
};

const en: TierStrings = {
  tiers: { advanced: "Advanced", normal: "Normal", lite: "Lite" },
  admin: "Admin",
  approver: "Approver",
  settings: "Settings",
  tabs: { mine: "My settings", organisation: "Organisation", users: "Users", usage: "Usage", documentation: "Documentation" },
  documentation: {
    choose: "Choose a document",
    docs: { architecture: "Architecture", security: "Security", aiops: "AIOps monitoring" },
  },
  save: "Save",
  saving: "Saving…",
  saved: "Saved.",
  failed: "That could not be saved. Try again in a moment.",
  errors: {
    above_bound: "The value is over the limit, which is {max}.",
    above_cap: "Your own cap can be at most {max}.",
    number: "Give a number above zero.",
    locked: "The operator has locked this setting.",
    model_name: "That is not a model's name.",
    model_in_use: "The model is the default or the fallback model. Change that first.",
    not_allowed: "The model must be one of the allowed models.",
    no_data_key: "Keys cannot be saved, because the service has no encryption key set.",
    user_exists: "The user is already in the list.",
    choice_not_allowed: "Your usage tier does not allow that choice.",
    email: "Give an e-mail address.",
    invalid: "The value is not valid.",
  },
  model: "Model",
  effort: "Reasoning level",
  effortShort: "Reasoning",
  efforts: { low: "Low", medium: "Medium", high: "High", xhigh: "Very high", max: "Highest" },
  effortDefault: "Default",
  modelDefault: "Default model",
  mine: {
    tier: "Usage tier",
    startChoice: "Defaults for a new session",
    liteModel: "The Lite tier uses the organisation's default model.",
    ownCap: { label: "Own cost cap, €", hint: "Empty: the cap the organisation gave." },
    caps: "Caps",
    capUser: "User",
    capSession: "Session",
    noCap: "no cap",
    usage: "Your usage",
    usedOf: "{used} / {cap}",
    usedOnly: "{used}",
    nearCap: "close to the cap",
    capFull: "the cap is full",
    resetsOn: "resets on {date}",
    resetsNever: "never resets",
    sessions: "Sessions in progress",
    noSessions: "No sessions in progress.",
    agents: "Running wizards",
    key: "Own Anthropic API key",
    keyNone: "No key",
    keyAdd: "Add a key",
    keyInUse: "In use ••••{tail}",
    keyNotUsed: "Saved ••••{tail}, not in use on this usage tier",
    keyChange: "Change or remove",
    keyUsage: "Usage with your own key is not shown here and does not count against the caps.",
    gateApproval: "Gate approval",
  },
  org: {
    groups: {
      gate: "Gate approval",
      provider: "Model provider",
      models: "Models",
      tiers: "Usage tier caps",
      caps: "Organisation's caps",
      rates: "Usage limits",
      security: "Security",
    },
    protections: {
      title: "Protections of the installation",
      hint: "The installation sets these; they cannot be changed here. A row shows the setting. It does not prove that the platform's network enforces it.",
      agent: "Agent isolation",
      agentIn: {
        pod: "Each session has a pod of its own",
        container: "The sessions share one container",
        api: "The agent runs in the API's container",
      },
      network: "Agent's network access",
      networkTo: {
        listed: "Only the hosts on the allowed list",
        public: "Every public address (port 443)",
        shared: "The same connections as the API",
      },
      malware: "Malware scan of files",
      data: "Encryption of the database's contents",
    },
    intro: "An empty field goes back to the installation's default.",
    fields: {
      gate_approval: { label: "Who approves a gate" },
      provider: { label: "Provider", hint: "Messages and documents are sent to the chosen provider." },
      provider_resource: { label: "Azure Foundry resource" },
      default_model: { label: "Default model", hint: "The Lite tier always uses this." },
      fallback_model: { label: "Fallback model" },
      agent_effort: { label: "Default reasoning level" },
      own_keys: { label: "Own API key on the Advanced and Normal tiers" },
      web_search: {
        label: "Web search on the Advanced tier",
        hint: "The wizard can look up current facts on the web. The search query goes to the model provider's search service. Not on Amazon Bedrock. The installation allows search with WIZARD_WEB_SEARCH=1; without it, the choice stays off.",
      },
      content_check: {
        label: "Content check of uploaded files",
        hint: "Refuses images and documents with hate, sexual content, violence or self-harm. The file is sent to the checking service. While this is off, the content of uploads is not checked. The installation names the service with WIZARD_CONTENT_SAFETY_ENDPOINT; without it, the choice stays off.",
      },
      personal_data_check: {
        label: "Warning about personal data",
        hint: "Tells the user when an uploaded file seems to contain personal identity codes, bank account numbers, payment card numbers, phone numbers or email addresses. The file is read on the wizard's own server and is not refused. Names, addresses and what images show are not detected.",
      },
      user_cap_usd: { label: "Normal and Lite, user" },
      session_cap_usd: { label: "Normal and Lite, session" },
      advanced_user_cap_usd: { label: "Advanced, user" },
      advanced_session_cap_usd: { label: "Advanced, session" },
      cap_reset: {
        label: "Users' usage resets",
        hint: "At 00:00 UTC. Changing the period can reset usage at once.",
      },
      cap_reset_weekday: { label: "Reset day" },
      cap_reset_day: { label: "Reset day of the month" },
      deployment_cap_usd: { label: "Whole installation per month" },
      agent_budget_usd: { label: "One start of the wizard" },
      cost_warn_ratio: { label: "Warning when this much of a cap is used" },
      chat_turns_per_minute: { label: "Chat messages" },
      metered_calls_per_hour: { label: "Metered calls" },
      sessions_per_user: { label: "Sessions in progress" },
      live_agents_per_user: { label: "Running wizards" },
      session_input_mb: { label: "Largest size of a session's files" },
    },
    capResets: {
      weekly: "Weekly",
      monthly: "Monthly",
      quarterly: "Quarterly (January, April, July, October)",
      never: "Never",
    },
    gateModes: {
      self: "The maker approves",
      second: "A second person approves",
      poc: "Only the test run (Gate 3) needs a second approver",
    },
    fewApprovers: {
      "0": "There are no approvers yet, so gates will be left waiting. Until then an admin can approve a gate with an override and a written reason.",
      "1": "There is only 1 approver, and an approver cannot approve a gate of their own session. An admin can approve it with an override and a written reason.",
    },
    markApprovers: "Mark approvers",
    providers: {
      deployment: "The installation's own account",
      anthropic: "Anthropic API",
      foundry: "Azure Foundry",
    },
    providerKey: "Provider key",
    keyStored: "A key is saved, encrypted.",
    keyMissing: "No key is saved. The wizard does not answer until one is given.",
    keyNew: "New key",
    keySave: "Save key",
    keyRemove: "Remove key",
    noDataKey: "Keys cannot be saved, because the service has no encryption key set.",
    modelList: "Allowed models",
    modelAdd: "The model's name at the provider",
    modelAddButton: "Add",
    modelRemove: "Remove {model}",
    forAdvanced: "Model",
    forNormal: "Normal tier",
    hasEffort: "Reasoning level",
    noFallback: "No fallback model",
    on: "On",
    off: "Off",
    locked: "Locked by the operator",
    atMost: "at most {max}",
    noLimit: "no limit",
    units: {
      eurUser: "€ / user",
      eurSession: "€ / session",
      usdMonth: "USD / month",
      usd: "USD",
      percent: "%",
      minute: "/ min / user",
      hour: "/ h / user",
      count: "/ user",
      mb: "MB",
    },
  },
  users: {
    intro: "Access is given in the sign-in service, the usage tier here.",
    inviteTitle: "Invite a user",
    email: "E-mail",
    invite: "Invite",
    inviteNote: "No e-mail is sent.",
    person: "User",
    tier: "Usage tier",
    cap: "Own cap, €",
    capHint: "the tier's cap {cap}",
    used: "Used",
    invited: "has not signed in yet",
    unknown: "Unknown user",
    remove: "Remove from the list",
    removeAsk: "Remove {email}? The address, the marks and the own key are removed. Sessions are kept.",
    removeYes: "Remove",
    cancel: "Cancel",
    approverNoEffect: "The approver mark has no effect now, because the maker approves the gates.",
  },
  usage: {
    deployment: "Whole installation, {month}",
    users: "Users",
    sessions: "Sessions",
    noSessions: "No usage.",
    noUsers: "No users.",
    used: "Used",
    session: "Session",
    maker: "Maker",
    changeCaps: "Change caps",
    more: "The 200 most recently used sessions are included.",
    private: "Usage amounts are shown, never messages.",
  },
  approvals: {
    title: "Awaiting your approval",
    none: "No session awaits your approval.",
    by: "Made by {name}",
    gate: "Gate {n}: {topic}",
    noApprover: "no approver",
    readOnly: "You see the session until the gate is approved. You cannot change it.",
    aiNotice: "The requirements, solution steps, results and package are generated by AI. Check them before you approve.",
    send: "Send for approval",
    sending: "Sending…",
    sendNote: "A second person approves this gate and sees the session until then.",
    sent: "Awaiting a second person's approval. A change to the session withdraws the request.",
    sentNone: "The organisation has no approver for this gate. Ask an admin to mark one or to approve the gate with an override.",
    leaveWaiting: "Send with items of the test run left undecided",
    leftUndecided: "(Items of the test run left undecided: {n})",
    waitingItems: "Items of the test run the maker left undecided: {n}. They are not fully tested.",
    approve: "Approve",
    approving: "Approving…",
    overrideTitle: "The gate has no approver, so an admin can approve it with an override.",
    overrideOwn: "The gate has no second approver. As an admin you can approve it with an override.",
    reason: "Reason (goes to the audit log and the session's history)",
    reasonShort: "Write a reason of at least 5 characters.",
    override: "Approve with an override",
    changed: "The session changed or the gate is already decided. Read the page again.",
    notReady: "The gate cannot be approved yet, because its content is not finished.",
    gone: "The session no longer awaits your approval.",
    history: "Approvals",
    actions: {
      requested: "Gate {n} sent for approval",
      approved: "Gate {n} approved: {name}",
      overridden: "Gate {n} approved with an override: {name}. Reason: {reason}",
    },
    someone: "removed user",
    conversation: "Conversation",
    user: "Maker",
    wizard: "Wizard",
    requirements: "Requirements",
    assumptions: "Assumptions",
    solution: "Steps",
    diagram: "Workflow",
    diagramFailed: "The diagram could not be shown.",
    fields: "Fields of the result",
    files: "Package files",
    result: "Result of the test run",
    noResult: "There is no result of a test run.",
    empty: "No information.",
    business: {
      domain: "Domain",
      currentProcess: "Current process",
      expectedValue: "Expected value",
      painPoints: "Pain points",
      intendedUsers: "Users",
      reviewers: "Reviewers",
    },
  },
};

export const TIER_STRINGS = { fi, en } as const;
