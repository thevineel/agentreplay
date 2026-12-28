import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  transpilePackages: ["@agentreplay/contracts"],
};

export default nextConfig;
