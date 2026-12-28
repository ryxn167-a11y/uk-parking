const STORAGE_KEY = 'uk-parking:bank-holidays:v1';
const TTL_MS = 7 * 24 * 60 * 60 * 1000;

interface CachedHolidays {
  fetchedAt: number;
  entries: [string, string][];
}

export async function loadUkBankHolidays(): Promise<Map<string, string>> {
  try {
    const cachedRaw = localStorage.getItem(STORAGE_KEY);
    if (cachedRaw) {
      const cached = JSON.parse(cachedRaw) as CachedHolidays;
      if (Date.now() - cached.fetchedAt < TTL_MS && Array.isArray(cached.entries)) {
        return new Map(cached.entries);
      }
    }
  } catch {
    // Ignore storage errors
  }

  try {
    const res = await fetch('https://www.gov.uk/bank-holidays.json');
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = (await res.json()) as {
      'england-and-wales'?: { events?: Array<{ date: string; title: string }> };
    };
    const events = data['england-and-wales']?.events ?? [];
    const entries: [string, string][] = events.map((e) => [e.date, e.title]);
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({ fetchedAt: Date.now(), entries }));
    } catch {
      // Ignore quota errors
    }
    return new Map(entries);
  } catch {
    return new Map();
  }
}
