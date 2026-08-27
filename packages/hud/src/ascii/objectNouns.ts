/**
 * P32/P33 — Jarvis-style object projection vocabulary + auto-detection.
 *
 * When the user (or she) mentions an object — "i saw a car today" — the
 * watcher summons a live construction of it into the hologram. Since P33 the
 * projector BUILDS any noun in real time via the shape grammar
 * (src/three/shapeGrammar.ts) — the vocabulary below only tunes speech
 * detection (synonyms → canonical noun); it is NOT a list of stored models.
 * Anything typed in the projector picker (P) is constructed live too.
 */

export const OBJECT_VOCAB: Record<string, string[]> = {
  car: ["car", "cars", "automobile", "suv", "truck", "taxi"],
  cat: ["cat", "cats", "kitten", "kitty"],
  dog: ["dog", "dogs", "puppy"],
  plane: ["plane", "planes", "airplane", "aeroplane", "jet", "aircraft"],
  building: ["building", "buildings", "house", "tower", "skyscraper", "castle", "haveli"],
  heart: ["heart", "hearts", "love", "pyar"],
  rocket: ["rocket", "rockets", "spaceship", "spacecraft"],
  star: ["star", "stars", "sitara"],
  moon: ["moon", "chand", "crescent"],
  flower: ["flower", "flowers", "rose", "roses", "lotus", "gulab"],
  tree: ["tree", "trees", "forest", "jungle"],
  bird: ["bird", "birds", "sparrow", "eagle", "parrot"],
  fish: ["fish", "fishes", "whale", "dolphin"],
  boat: ["boat", "boats", "ship", "ships", "yacht"],
  robot: ["robot", "robots", "android", "jarvis", "machine"],
  coffee: ["coffee", "chai", "tea", "cup", "mug"],
  book: ["book", "books", "novel", "kitab"],
  sun: ["sun", "sunshine", "sunset", "sunrise"],
  cloud: ["cloud", "clouds", "rain", "storm"],
  butterfly: ["butterfly", "butterflies", "titli"],
  crown: ["crown", "queen", "king", "tiara"],
  sword: ["sword", "swords", "katana", "blade"],
  music: ["music", "song", "songs", "guitar", "piano", "gana"],
  pizza: ["pizza", "burger", "food", "cake"],
  diamond: ["diamond", "jewel", "gem", "heera"],
  dragon: ["dragon", "naga"],
  planet: ["planet", "world", "mars", "jupiter"],
  clock: ["clock", "watch", "time"],
  castle: ["castle", "fort", "mahal"],
};

export const OBJECT_IDS = Object.keys(OBJECT_VOCAB);

// reverse lookup: word → canonical id
const WORD_TO_ID: Record<string, string> = {};
for (const [id, words] of Object.entries(OBJECT_VOCAB)) {
  for (const w of words) WORD_TO_ID[w] = id;
}

/** Find the first object noun mentioned in text → canonical id (or null). */
export function detectObject(text: string): string | null {
  if (!text) return null;
  const words = text.toLowerCase().replace(/[^a-z\s]/g, " ").split(/\s+/);
  for (const w of words) {
    const id = WORD_TO_ID[w];
    if (id) return id;
  }
  return null;
}

/**
 * Watcher — subscribes to the store and auto-summons projections when an
 * object noun appears in fresh speech (user transcript, ASR partials, or her
 * streamed reply). Debounced: the same object won't re-summon within 8s.
 * Call once at boot.
 */
let watcherStarted = false;
export function startProjectionWatcher() {
  if (watcherStarted) return;
  watcherStarted = true;

  // dynamic import avoids a circular dep (store imports nothing from here,
  // but this keeps the module graph one-directional either way)
  import("../store/holo").then(({ useHolo }) => {
    let lastSummon = { id: "", ts: 0 };

    const scan = (text: string) => {
      const id = detectObject(text);
      if (!id) return;
      const now = Date.now();
      if (id === lastSummon.id && now - lastSummon.ts < 8000) return;
      lastSummon = { id, ts: now };
      useHolo.getState().summonObject(id);
    };

    useHolo.subscribe((s, prev) => {
      if (s.partial !== prev.partial && s.partial.length > prev.partial.length) {
        scan(s.partial.slice(prev.partial.length > 3 ? prev.partial.length - 3 : 0));
      }
      if (s.transcript !== prev.transcript) scan(s.transcript);
      // her reply too — "oh, a car!" projects the car as she says it
      if (s.pendingResponse !== prev.pendingResponse && s.pendingResponse.length > prev.pendingResponse.length) {
        scan(s.pendingResponse.slice(prev.pendingResponse.length > 3 ? prev.pendingResponse.length - 3 : 0));
      }
    });
  });
}
