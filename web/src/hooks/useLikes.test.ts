import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { MAX_LIKES, useLikes } from "./useLikes";

beforeEach(() => localStorage.clear());

describe("useLikes", () => {
  it("validates, dedupes case-insensitively, and accepts a github URL", () => {
    const { result } = renderHook(() => useLikes());
    let r = "";
    act(() => void (r = result.current.add("not a repo")));
    expect(r).toBe("invalid");
    act(() => void (r = result.current.add("https://github.com/facebook/react/")));
    expect(r).toBe("ok");
    expect(result.current.likes).toEqual(["facebook/react"]);
    act(() => void (r = result.current.add("Facebook/React")));
    expect(r).toBe("duplicate");
  });

  it("caps at MAX_LIKES and persists to localStorage", () => {
    localStorage.setItem("ghrec.likes", JSON.stringify(Array.from({ length: MAX_LIKES }, (_, i) => `o/r${i}`)));
    const { result } = renderHook(() => useLikes());
    let r = "";
    act(() => void (r = result.current.add("o/extra")));
    expect(r).toBe("full");
    act(() => result.current.remove("o/r0"));
    expect(JSON.parse(localStorage.getItem("ghrec.likes")!)).toHaveLength(MAX_LIKES - 1);
  });

  it("ignores corrupt storage", () => {
    localStorage.setItem("ghrec.likes", "{not json");
    expect(renderHook(() => useLikes()).result.current.likes).toEqual([]);
  });
});
