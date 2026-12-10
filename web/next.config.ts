import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  // `next dev` would otherwise write AI-agent instructions into web/AGENTS.md on every start
  agentRules: false,
};

export default nextConfig;
