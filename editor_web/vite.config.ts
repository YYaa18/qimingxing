import { defineConfig } from "vite";
import { viteSingleFile } from "vite-plugin-singlefile";
import fs from "node:fs";
import path from "node:path";

const outputDir = path.resolve(
  __dirname,
  "../shell_macos/Sources/QimingxingUI/Resources/LiveDocEditor"
);

export default defineConfig({
  plugins: [
    viteSingleFile(),
    {
      name: "trim-generated-html-whitespace",
      closeBundle() {
        const file = path.join(outputDir, "index.html");
        if (!fs.existsSync(file)) return;
        const html = fs.readFileSync(file, "utf8");
        fs.writeFileSync(file, html.replace(/[ \t]+$/gm, ""));
      },
    },
  ],
  build: {
    target: "es2022",
    outDir: outputDir,
    emptyOutDir: true,
    assetsInlineLimit: 100000000,
    cssCodeSplit: false,
    rollupOptions: {
      output: {
        inlineDynamicImports: true,
      },
    },
  },
  test: {
    environment: "jsdom",
    include: ["tests/**/*.test.ts", "src/**/*.test.ts"],
  },
});
