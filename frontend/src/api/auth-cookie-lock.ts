const storeName = "requests";
const requestTimeoutMs = 15_000;

function openLockDatabase(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const opening = indexedDB.open("takt-auth-cookie-lock", 1);
    opening.onupgradeneeded = () => { opening.result.createObjectStore(storeName); };
    opening.onsuccess = () => { resolve(opening.result); };
    opening.onerror = () => { reject(opening.error ?? new Error("Cannot open auth cookie lock database")); };
  });
}

function runTransaction<T>(
  database: IDBDatabase,
  name: string,
  task: (signal: AbortSignal) => Promise<T>,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const transaction = database.transaction(storeName, "readwrite");
    const store = transaction.objectStore(storeName);
    const controller = new AbortController();
    let result: Promise<T> | undefined;
    let settled = false;
    let timeout: ReturnType<typeof setTimeout> | undefined;

    function holdLock() {
      const request = store.get(name);
      request.onsuccess = () => {
        if (!result) {
          timeout = setTimeout(() => { controller.abort(); }, requestTimeoutMs);
          result = Promise.resolve().then(() => task(controller.signal));
          // Observe both outcomes immediately, then deliver the result after releasing the lock.
          void result.then(() => { settled = true; }, () => { settled = true; });
        }
        // A pending read keeps the transaction active across the short network operation.
        if (!settled) holdLock();
      };
    }

    transaction.onabort = () => {
      clearTimeout(timeout);
      controller.abort();
      reject(transaction.error ?? new DOMException("Auth cookie lock aborted", "AbortError"));
    };
    transaction.oncomplete = () => {
      clearTimeout(timeout);
      if (result) resolve(result);
      else reject(new DOMException("Auth cookie lock did not run", "AbortError"));
    };
    holdLock();
  });
}

export async function withIndexedDbAuthCookieLock<T>(
  name: string,
  task: (signal?: AbortSignal) => Promise<T>,
): Promise<T> {
  if (typeof indexedDB === "undefined") return task();

  let database: IDBDatabase;
  try {
    database = await openLockDatabase();
  } catch {
    // Preserve the existing single-tab path when browser policy blocks storage.
    return task();
  }

  try {
    return await runTransaction(database, name, task);
  } finally {
    database.close();
  }
}
