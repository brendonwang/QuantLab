import { execFileSync } from "node:child_process";
import type { NextConfig } from "next";

const fullGitSha = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/;
const checkoutSourceRevision = execFileSync(
  "git",
  ["rev-parse", "HEAD"],
  { encoding: "utf8" },
).trim();
const sourceRevision = process.env.QUANTLAB_SOURCE_REVISION ?? checkoutSourceRevision;

if (!fullGitSha.test(checkoutSourceRevision)) {
  throw new Error("Checked-out source revision must be a full lowercase Git SHA.");
}

if (!fullGitSha.test(sourceRevision) || sourceRevision !== checkoutSourceRevision) {
  throw new Error("QUANTLAB_SOURCE_REVISION must match the checked-out full Git SHA.");
}

const nextConfig: NextConfig = {
  output: "export",
  env: {
    NEXT_PUBLIC_QUANTLAB_SOURCE_SHA: sourceRevision,
  },
};

export default nextConfig;
