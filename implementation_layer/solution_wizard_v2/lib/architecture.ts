import type { Locale } from "@/lib/i18n";
import type { ApiSecurityState } from "@/lib/wizard-api-client";

/**
 * The wizard's parts for the diagram on the admin's architecture page, with what
 * this installation has set for each. It names no address, host or key: only
 * which choice is in force. Like the admin documentation it fits any
 * installation, so no hosting platform belongs in it (architecture.test.ts).
 */

export type SignIn = "proxy" | "supabase" | "dev";
export type Tone = "ok" | "warn" | "off";
export type PartId =
  | "user" | "signin" | "web" | "api" | "monitoring" | "storage" | "checks"
  | "agent" | "test" | "network" | "model";

export interface PartState {
  tone: Tone;
  text: string;
}

export interface Part {
  id: PartId;
  name: string;
  what: string;
  /** What this installation has set; left out where there is nothing to set or the api does not say. */
  states: PartState[];
  /** The settings an installer changes it with. */
  settings: string[];
}

export interface Flow {
  id: string;
  name: string;
  steps: { link: LinkId; text: string }[];
}

export const BOX = { width: 160, height: 54 };
export const VIEW = { width: 720, height: 304 };
const COLUMN = [2, 188, 374, 558];
const ROW = [2, 118, 226];

export const PLACE: Record<PartId, [number, number]> = {
  user: [COLUMN[0], ROW[0]],
  signin: [COLUMN[1], ROW[0]],
  web: [COLUMN[2], ROW[0]],
  api: [COLUMN[3], ROW[0]],
  storage: [COLUMN[0], ROW[1]],
  checks: [COLUMN[1], ROW[1]],
  agent: [COLUMN[2], ROW[1]],
  test: [COLUMN[3], ROW[1]],
  monitoring: [COLUMN[0], ROW[2]],
  network: [COLUMN[2], ROW[2]],
  model: [COLUMN[3], ROW[2]],
};

const middle = (id: PartId) => PLACE[id][0] + BOX.width / 2;
const across = (from: PartId, to: PartId): [number, number][] => {
  const y = PLACE[from][1] + BOX.height / 2;
  return [[PLACE[from][0] + BOX.width, y], [PLACE[to][0], y]];
};
const below = (from: PartId, to: PartId): [number, number][] => [
  [middle(from), PLACE[from][1] + BOX.height],
  [middle(to), PLACE[to][1]],
];
/** The line the api's own arrows share, between the first two rows. */
const BUS = 87;
const fromApi = (to: PartId): [number, number][] => [
  [middle("api"), ROW[0] + BOX.height],
  [middle("api"), BUS],
  [middle(to), BUS],
  [middle(to), PLACE[to][1]],
];
/** The test run's own way to the monitoring, between the last two rows. */
const LOWER = 199;
const GAP = (COLUMN[0] + BOX.width + COLUMN[1]) / 2;

export const LINKS = {
  "user-signin": { from: "user", to: "signin", points: across("user", "signin") },
  "signin-web": { from: "signin", to: "web", points: across("signin", "web") },
  "web-api": { from: "web", to: "api", points: across("web", "api") },
  "api-storage": { from: "api", to: "storage", points: fromApi("storage") },
  "api-checks": { from: "api", to: "checks", points: fromApi("checks") },
  "api-agent": { from: "api", to: "agent", points: fromApi("agent") },
  "api-test": { from: "api", to: "test", points: below("api", "test") },
  "api-monitoring": {
    from: "api",
    to: "monitoring",
    points: [
      [middle("api"), ROW[0] + BOX.height],
      [middle("api"), BUS],
      [GAP, BUS],
      [GAP, ROW[2] + BOX.height / 2],
      [COLUMN[0] + BOX.width, ROW[2] + BOX.height / 2],
    ],
  },
  "agent-network": { from: "agent", to: "network", points: below("agent", "network") },
  "network-model": { from: "network", to: "model", points: across("network", "model") },
  "test-monitoring": {
    from: "test",
    to: "monitoring",
    points: [
      [COLUMN[3] + 30, ROW[1] + BOX.height],
      [COLUMN[3] + 30, LOWER],
      [middle("monitoring"), LOWER],
      [middle("monitoring"), ROW[2]],
    ],
  },
  "test-model": { from: "test", to: "model", points: below("test", "model") },
} satisfies Record<string, { from: PartId; to: PartId; points: [number, number][] }>;
export type LinkId = keyof typeof LINKS;

type Choice = [tone: Tone, text: string];

interface Text {
  names: Record<PartId, string>;
  what: Record<PartId, string>;
  signIn: Record<SignIn, Choice>;
  userToken: Record<"on" | "off", Choice>;
  data: Record<"on" | "off", Choice>;
  malware: Record<"on" | "off", Choice>;
  content: Record<"on" | "off", Choice>;
  agent: Record<ApiSecurityState["agent"], Choice>;
  network: Record<ApiSecurityState["agent_network"], Choice>;
  test: Record<NonNullable<ApiSecurityState["test_runs"]>, Choice>;
  monitoring: Record<"on" | "off", Choice>;
  monitoringText: Record<"on" | "off", Choice>;
  flows: Flow[];
  ui: {
    diagram: string;
    follow: string;
    previous: string;
    next: string;
    settings: string;
    tones: Record<Tone, string>;
    note: string;
  };
}

export const ARCHITECTURE: Record<Locale, Text> = {
  en: {
    names: {
      user: "User's browser",
      signin: "Sign-in",
      web: "Web app",
      api: "Wizard API",
      storage: "Storage",
      checks: "File checks",
      agent: "Agent",
      test: "Test run",
      monitoring: "Monitoring",
      network: "Agent's network",
      model: "Language model",
    },
    what: {
      user: "The browser talks to the sign-in and the web app. It never calls the API.",
      signin: "Says who the user is, and which users are admins.",
      web: "The user interface. It calls the API from the server.",
      api: "Sessions, gates, usage limits, settings and files. It decides who may do what; the web app only shows it.",
      storage: "The database has the conversations, blueprint versions, users and settings. The session files have each session's inputs, package and run results. The data key encrypts the conversations, blueprints and email addresses. The wizard does not encrypt the files: they need an encrypted disk.",
      checks: "Each uploaded file's type is checked from its content, and files with macros or scripts are refused. The checks below come on top of that. The content check sends the file to a service outside the installation.",
      agent: "Holds the conversation, chooses GAIK components and writes the blueprint and the PoC package. It works with a limited set of tools.",
      test: "Runs the generated PoC apart from the rest, each run in an environment of its own.",
      monitoring: "Logs, metrics and traces of what the wizard does. The wizard works without it.",
      network: "Where the agent's connections can go. The agent needs at least its language model.",
      model: "Answers the agent and the test runs. What users write goes to the model's provider, unless the model runs on your own server.",
    },
    signIn: {
      proxy: ["ok", "Sign-in service"],
      supabase: ["ok", "Supabase accounts"],
      dev: ["warn", "Test accounts"],
    },
    userToken: {
      on: ["ok", "Checks each user"],
      off: ["warn", "Trusts the web app"],
    },
    data: {
      on: ["ok", "Conversations encrypted"],
      off: ["warn", "Not encrypted"],
    },
    malware: {
      on: ["ok", "Malware scan on"],
      off: ["warn", "No malware scan"],
    },
    content: {
      on: ["ok", "Content check on"],
      off: ["warn", "Content check off"],
    },
    agent: {
      pod: ["ok", "One per session"],
      container: ["warn", "Shared container"],
      api: ["warn", "In the API's container"],
    },
    network: {
      listed: ["ok", "Listed hosts only"],
      public: ["warn", "All public addresses"],
      shared: ["warn", "Same as the API's"],
    },
    test: {
      own_key: ["ok", "Model key of its own"],
      shared_key: ["warn", "Shared model key"],
      off: ["off", "Not in use"],
    },
    monitoring: {
      on: ["ok", "In use"],
      off: ["off", "Not in use"],
    },
    monitoringText: {
      on: ["off", "Stores conversations if the user allows it"],
      off: ["ok", "Stores no conversations"],
    },
    flows: [
      {
        id: "run",
        name: "From message to test run",
        steps: [
          { link: "web-api", text: "The user's message or file goes from the web app to the API." },
          { link: "api-checks", text: "A file is checked before it is stored." },
          { link: "api-storage", text: "The conversation and the files are stored." },
          { link: "api-agent", text: "The API passes the message to the session's agent." },
          { link: "agent-network", text: "The agent calls its model over the network it is allowed to use." },
          { link: "network-model", text: "The model answers, and the agent writes its reply or the package." },
          { link: "api-test", text: "When a test starts, the package runs in the sandbox." },
          { link: "test-model", text: "The package can call a model too." },
          { link: "api-monitoring", text: "The API reports what was done, how long it took and what it cost." },
          { link: "test-monitoring", text: "A test run can report its own model calls too, if the installation has turned that on." },
        ],
      },
      {
        id: "signin",
        name: "Sign-in",
        steps: [
          { link: "user-signin", text: "The user signs in." },
          { link: "signin-web", text: "The web app learns who the user is and whether they are an admin." },
          { link: "web-api", text: "The web app calls the API for that user, who gets only their own sessions." },
        ],
      },
    ],
    ui: {
      diagram: "The wizard's parts in this installation",
      follow: "What to follow",
      previous: "Previous step",
      next: "Next step",
      settings: "Settings",
      tones: { ok: "Protection on", warn: "Check before real use", off: "Optional" },
      note: "The states come from this installation's settings. They do not prove that the platform's network enforces them.",
    },
  },
  fi: {
    names: {
      user: "Käyttäjän selain",
      signin: "Kirjautuminen",
      web: "Web-sovellus",
      api: "Wizardin API",
      storage: "Tallennus",
      checks: "Tiedostojen tarkistus",
      agent: "Agentti",
      test: "Testiajo",
      monitoring: "Valvonta",
      network: "Agentin verkko",
      model: "Kielimalli",
    },
    what: {
      user: "Selain on yhteydessä kirjautumiseen ja web-sovellukseen. Se ei koskaan kutsu API:a.",
      signin: "Kertoo, kuka käyttäjä on ja ketkä ovat admineja.",
      web: "Käyttöliittymä. Se kutsuu API:a palvelimelta.",
      api: "Sessiot, hyväksynnät, käyttörajat, asetukset ja tiedostot. API päättää, kuka saa tehdä mitä; web-sovellus vain näyttää sen.",
      storage: "Tietokannassa ovat keskustelut, suunnitelman versiot, käyttäjät ja asetukset. Sessioiden tiedostoissa ovat syötteet, paketti ja ajojen tulokset. Data-avain salaa keskustelut, suunnitelmat ja sähköpostiosoitteet. Wizard ei salaa tiedostoja: ne tarvitsevat salatun levyn.",
      checks: "Jokaisen ladatun tiedoston tyyppi tarkistetaan sisällöstä, ja makroja tai skriptejä sisältävät tiedostot hylätään. Alla olevat tarkistukset tulevat sen lisäksi. Sisältötarkistus lähettää tiedoston asennuksen ulkopuoliseen palveluun.",
      agent: "Käy keskustelun, valitsee GAIK-komponentit ja kirjoittaa suunnitelman (blueprint) ja PoC-paketin. Sillä on käytössään rajattu joukko työkaluja.",
      test: "Ajaa tuotetun PoC:n muusta erillään, jokaisen ajon omassa ympäristössään.",
      monitoring: "Lokit, mittarit ja jäljet siitä, mitä wizard tekee. Wizard toimii ilman sitä.",
      network: "Minne agentti saa ottaa yhteyden. Se tarvitsee vähintään kielimallinsa.",
      model: "Vastaa agentille ja testiajoille. Käyttäjien kirjoittama teksti menee mallin tarjoajalle, ellei malli ole omalla palvelimella.",
    },
    signIn: {
      proxy: ["ok", "Kirjautumispalvelu"],
      supabase: ["ok", "Supabase-tilit"],
      dev: ["warn", "Testitunnukset"],
    },
    userToken: {
      on: ["ok", "Tarkistaa käyttäjän"],
      off: ["warn", "Luottaa web-sovellukseen"],
    },
    data: {
      on: ["ok", "Keskustelut salattu"],
      off: ["warn", "Ei salattu"],
    },
    malware: {
      on: ["ok", "Virustarkistus päällä"],
      off: ["warn", "Ei virustarkistusta"],
    },
    content: {
      on: ["ok", "Sisältötarkistus päällä"],
      off: ["warn", "Sisältötarkistus pois"],
    },
    agent: {
      pod: ["ok", "Joka sessiolla oma"],
      container: ["warn", "Yhteinen kontti"],
      api: ["warn", "API:n kontissa"],
    },
    network: {
      listed: ["ok", "Vain sallitut osoitteet"],
      public: ["warn", "Julkiset osoitteet"],
      shared: ["warn", "Samat kuin API:lla"],
    },
    test: {
      own_key: ["ok", "Oma mallin avain"],
      shared_key: ["warn", "Yhteinen mallin avain"],
      off: ["off", "Ei käytössä"],
    },
    monitoring: {
      on: ["ok", "Käytössä"],
      off: ["off", "Ei käytössä"],
    },
    monitoringText: {
      on: ["off", "Tallentaa keskustelut, jos käyttäjä sallii sen"],
      off: ["ok", "Ei tallenna keskusteluja"],
    },
    flows: [
      {
        id: "run",
        name: "Viestistä testiajoon",
        steps: [
          { link: "web-api", text: "Käyttäjän viesti tai tiedosto menee web-sovelluksesta API:lle." },
          { link: "api-checks", text: "Tiedosto tarkistetaan ennen tallennusta." },
          { link: "api-storage", text: "Keskustelu ja tiedostot tallennetaan." },
          { link: "api-agent", text: "API välittää viestin session agentille." },
          { link: "agent-network", text: "Agentti kutsuu malliaan sallittua verkkoyhteyttä pitkin." },
          { link: "network-model", text: "Malli vastaa, ja agentti kirjoittaa vastauksen tai paketin." },
          { link: "api-test", text: "Kun testi käynnistetään, paketti ajetaan sandboxissa." },
          { link: "test-model", text: "Myös paketti voi kutsua mallia." },
          { link: "api-monitoring", text: "API kertoo valvonnalle, mitä tehtiin, kauanko se kesti ja mitä se maksoi." },
          { link: "test-monitoring", text: "Myös testiajo voi kertoa omista mallikutsuistaan, jos asennus on ottanut sen käyttöön." },
        ],
      },
      {
        id: "signin",
        name: "Kirjautuminen",
        steps: [
          { link: "user-signin", text: "Käyttäjä kirjautuu sisään." },
          { link: "signin-web", text: "Web-sovellus saa tietää, kuka käyttäjä on ja onko hän admin." },
          { link: "web-api", text: "Web-sovellus kutsuu API:a käyttäjän puolesta, ja käyttäjä saa vain omat sessionsa." },
        ],
      },
    ],
    ui: {
      diagram: "Wizardin osat tässä asennuksessa",
      follow: "Mitä seurataan",
      previous: "Edellinen vaihe",
      next: "Seuraava vaihe",
      settings: "Asetukset",
      tones: { ok: "Suojaus päällä", warn: "Tarkista ennen oikeaa käyttöä", off: "Valinnainen" },
      note: "Tilat tulevat tämän asennuksen asetuksista. Ne eivät todista, että alustan verkko noudattaa niitä.",
    },
  },
};

const SETTINGS: Partial<Record<PartId, string[]>> = {
  signin: ["WIZARD_AUTH_MODE"],
  api: ["WIZARD_AUTH_MODE"],
  storage: ["WIZARD_DATA_KEYS"],
  checks: ["WIZARD_MALWARE_SCANNER", "WIZARD_CONTENT_SAFETY_ENDPOINT"],
  agent: ["WIZARD_AGENT_IMAGE"],
  network: ["WIZARD_AGENT_PROXY"],
  test: ["WIZARD_POC_RUNNER_IMAGE", "WIZARD_POC_RUNNER_SECRET"],
  monitoring: ["OTEL_EXPORTER_OTLP_ENDPOINT", "WIZARD_AIOPS_RECORD_TEXT"],
};

/** The parts in reading order, each with what this installation has set for it. */
export function architectureParts(
  locale: Locale,
  signIn: SignIn,
  state: ApiSecurityState | undefined,
): Part[] {
  const t = ARCHITECTURE[locale];
  const flag = (value: boolean | undefined, choices: Record<"on" | "off", Choice>) =>
    value === undefined ? undefined : choices[value ? "on" : "off"];
  const choices: Partial<Record<PartId, Array<Choice | undefined>>> = {
    signin: [t.signIn[signIn]],
    api: [flag(state?.user_token, t.userToken)],
    storage: [flag(state?.data_encrypted, t.data)],
    checks: [flag(state?.malware_scan, t.malware), flag(state?.content_check, t.content)],
    agent: [state && t.agent[state.agent]],
    network: [state && t.network[state.agent_network]],
    test: [state?.test_runs && t.test[state.test_runs]],
    monitoring: [
      flag(state?.monitoring, t.monitoring),
      state?.monitoring ? flag(state.monitoring_text, t.monitoringText) : undefined,
    ],
  };
  return (Object.keys(PLACE) as PartId[]).map((id) => ({
    id,
    name: t.names[id],
    what: t.what[id],
    states: (choices[id] ?? [])
      .filter((choice): choice is Choice => Boolean(choice))
      .map(([tone, text]) => ({ tone, text })),
    settings: SETTINGS[id] ?? [],
  }));
}
