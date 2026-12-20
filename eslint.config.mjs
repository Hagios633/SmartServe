import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,

  globalIgnores([
    ".next/**",
    "out/**",
    "build/**",
    "next-env.d.ts",

    // Python and Django environments
    ".venv/**",
    "venv/**",
    "**/__pycache__/**",

    // Generated and third-party files
    "node_modules/**",
    "staticfiles/**",
    "media/**",
    "coverage/**",
  ]),
]);

export default eslintConfig;
