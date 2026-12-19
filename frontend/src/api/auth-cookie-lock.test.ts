import { IDBFactory } from "fake-indexeddb";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { withIndexedDbAuthCookieLock } from "./auth-cookie-lock";

describe("auth cookies without Web Locks", () => {
  beforeEach(() => { vi.stubGlobal("indexedDB", new IDBFactory()); });
  afterEach(() => { vi.unstubAllGlobals(); });

  it("serializes cookie operations opened by separate database connections", async () => {
    let finishFirst!: () => void;
    const pending = new Promise<void>((resolve) => { finishFirst = resolve; });
    const firstStarted = vi.fn();
    const nextTask = vi.fn(() => Promise.resolve("second"));
    const first = withIndexedDbAuthCookieLock("qa-auth-cookies", async () => {
      firstStarted();
      await pending;
      return "first";
    });

    await vi.waitFor(() => { expect(firstStarted).toHaveBeenCalledOnce(); });
    const second = withIndexedDbAuthCookieLock("qa-auth-cookies", nextTask);
    try {
      await new Promise((resolve) => { setTimeout(resolve, 20); });
      expect(nextTask).not.toHaveBeenCalled();
    } finally {
      finishFirst();
    }

    await expect(Promise.all([first, second])).resolves.toEqual(["first", "second"]);
    expect(nextTask).toHaveBeenCalledOnce();
  });

  it("releases the transaction after a failed cookie operation", async () => {
    const failure = new Error("refresh failed");
    const first = withIndexedDbAuthCookieLock("qa-auth-cookies", () => Promise.reject(failure));
    const second = withIndexedDbAuthCookieLock("qa-auth-cookies", () => Promise.resolve("next"));

    await expect(first).rejects.toBe(failure);
    await expect(second).resolves.toBe("next");
  });
});
