import "@testing-library/jest-dom/vitest";
import { configure } from "@testing-library/react";

// Allow generous polling for async assertions under loaded container/CI runs;
// longer than Testing Library's 1000ms default but still bounded.
configure({ asyncUtilTimeout: 3000 });

Object.defineProperty(window, "scrollTo", {
  writable: true,
  value: () => {},
});

Object.defineProperty(window, "matchMedia", {
  writable: true,
  value: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => {},
  }),
});
