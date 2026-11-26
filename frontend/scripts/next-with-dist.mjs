/**
 * Run `next build` / `next start` with a separate distDir so production
 * artifacts do not overwrite the `.next` cache used by `next`dev`.
 */
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, "..");
const command = process.argv[2] || "build";

const env = {
  ...process.env,
  NEXT_DIST_DIR: process.env.NEXT_DIST_DIR || ".next-build",
};

// On Windows, npm's npx shim needs a shell; shell:false exits silently.
const result = spawnSync("npx", ["next", command, ...process.argv.slice(3)], {
  cwd: frontendRoot,
  stdio: "inherit",
  env,
  shell: true,
});

process.exit(result.status ?? 1);
