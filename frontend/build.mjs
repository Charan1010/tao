import { build } from "esbuild";
import { copyFile, mkdir, rm } from "node:fs/promises";
await rm("dist", { recursive: true, force: true });
await mkdir("dist/assets", { recursive: true });
await build({
  entryPoints: ["src/main.tsx"],
  bundle: true,
  minify: true,
  format: "esm",
  outdir: "dist/assets",
  entryNames: "studio",
  external: ["/studio-assets/devanagari.woff2"],
  sourcemap: false,
  define: { "process.env.NODE_ENV": '"production"' },
});
await copyFile("index.html", "dist/index.html");

await copyFile(
  "node_modules/@fontsource/noto-sans-devanagari/files/noto-sans-devanagari-devanagari-400-normal.woff2",
  "dist/assets/devanagari.woff2",
);
await copyFile(
  "node_modules/@fontsource/noto-sans-devanagari/LICENSE",
  "dist/OFL-Noto-Sans-Devanagari.txt",
);
