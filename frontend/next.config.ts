import type { NextConfig } from "next";

/**
 * Keep `next build` artifacts out of `.next` so a production build cannot
 * corrupt a running `next dev` server (missing chunk errors like ./897.js).
 */
const nextConfig: NextConfig = {
  distDir: process.env.NEXT_DIST_DIR || ".next",
};

export default nextConfig;
