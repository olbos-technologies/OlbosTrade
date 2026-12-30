/**
 * Landing-page copy that differs by brand.
 *
 * Everything the page says about what the system DOES (what a customer
 * can use, the plans, the track-record placeholders) is the
 * same for every brand, because it is the same platform and those statements
 * are verified against it. Only the framing differs: who the page is for, the
 * headline, and the community section.
 *
 * The truthfulness rules the Olbos page already follows apply to every brand
 * (see the comments in pages/Landing.tsx): say what exists, label what does not,
 * imply no track record, never promise returns. A guard test scans this file's
 * Cimphawng copy for promise-type wording.
 *
 * A test pins Olbos's strings, so a change to them is deliberate.
 */

import type { BrandConfig, BrandKey } from "./brands";

export interface CommunityCell { title: string; body: string }

export interface LandingCopy {
  eyebrow: string;
  h1: string;
  lede: string;
  finalHeading: string;
  /** Rendered only when present. Olbos has none. */
  community?: { eyebrow: string; heading: string; lede: string; cells: readonly CommunityCell[] };
}

const heroLede = (systemName: string) =>
  `${systemName} puts market conditions, charts, company filings and a trading journal in one place, so you can study the market and learn from your own trades. It is a research tool: it does not give investment advice, and customer accounts cannot place orders.`;

export function landingCopyFor(brand: Pick<BrandConfig, "key" | "systemName">): LandingCopy {
  return COPY[brand.key](brand.systemName);
}

const COPY: Record<BrandKey, (systemName: string) => LandingCopy> = {
  olbos: (systemName) => ({
    eyebrow: "Quantitative Market Research",
    h1: "Research smarter. Trade systematically.",
    lede: heroLede(systemName),
    finalHeading: "Start with the free plan.",
  }),
  cimphawng: (systemName) => ({
    eyebrow: "Market Research for the Zomi Community",
    h1: "A market research workspace for the Zomi community.",
    lede: heroLede(systemName),
    finalHeading: "Start with the free plan.",
    community: {
      eyebrow: "For the Zomi Community",
      heading: "Serious tools, built to be learned in the open.",
      lede:
        "Cimphawng Trading is made for Zomi traders and investors who want to study the market carefully and keep an honest record of their own trades.",
      cells: [
        {
          title: "Learn before you trade",
          body: "Study the market and keep a journal of your own trades. Customer accounts cannot place orders.",
        },
        {
          title: "English, with Zomi as it is reviewed",
          body: "The interface is in English, with a Zomi language switch. Zomi wording is added only after a Zomi speaker has reviewed it, so many screens are still English. Anything about orders, risk limits or the kill switch stays in English until the exact Zomi sentences are approved.",
        },
        {
          title: "The same platform",
          body: "Cimphawng Trading runs on the Olbos Trade platform: the same tools, the same plans and the same rules about what we claim. Only the name differs.",
        },
      ],
    },
  }),
};
