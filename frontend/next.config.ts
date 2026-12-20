import type { NextConfig } from "next";

const config: NextConfig = {
  poweredByHeader: false,
  // Use the TypeScript compiler API bundled with TypeScript 5.
  experimental: { useTypeScriptCli: false },
  devIndicators: false,
  async headers() {
    return [{
      source: "/:path*",
      headers: [
        { key: "Content-Security-Policy", value: "frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'" },
        { key: "X-Content-Type-Options", value: "nosniff" },
        { key: "Referrer-Policy", value: "no-referrer" },
      ],
    }];
  },
};
export default config;
