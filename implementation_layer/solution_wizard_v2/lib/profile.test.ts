import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { apiSignIn, type ApiProfile } from "@/lib/wizard-api-client";
import { getProfileInTime } from "@/lib/profile";

vi.mock("@/lib/current-user", () => ({ getCurrentUser: async () => ({ email: "user@example.com" }) }));
vi.mock("@/lib/logger", () => ({ logger: { error: vi.fn() } }));
vi.mock("@/lib/wizard-api-client", () => ({ apiSignIn: vi.fn(), wizardApiEnabled: () => true }));

const profile = { admin: false } as ApiProfile;

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

test("a profile that comes in time is given", async () => {
  vi.mocked(apiSignIn).mockResolvedValue(profile);
  await expect(getProfileInTime()).resolves.toBe(profile);
  expect(vi.getTimerCount()).toBe(0);
});

test("a page does not wait for a slow profile longer than two seconds", async () => {
  vi.mocked(apiSignIn).mockReturnValue(new Promise(() => {}));
  const answer = vi.fn();
  void getProfileInTime().then(answer);
  await vi.advanceTimersByTimeAsync(1_900);
  expect(answer).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(200);
  expect(answer).toHaveBeenCalledWith(null);
});
