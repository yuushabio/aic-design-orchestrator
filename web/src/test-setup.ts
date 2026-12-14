import "@testing-library/jest-dom/vitest";
import { resetDrafts } from "./store/drafts";
import { cacheClear } from "./lib/viewCache";
import { resetViewState } from "./store/viewState";

// form drafts, the layout data cache and the per-stage viewer state live in module state: no test starts with another test's
beforeEach(() => { resetDrafts(); cacheClear(); resetViewState(); });
