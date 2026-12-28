import { NextRequest, NextResponse } from "next/server";

const DEFAULT_API_URL = "http://localhost:8000";

function isSafePathSegments(segments: string[]): boolean {
  if (segments.length === 0) {
    return false;
  }
  return segments.every(
    (seg) =>
      seg.length > 0 &&
      seg !== "." &&
      seg !== ".." &&
      !seg.includes("\\") &&
      !seg.includes("\0"),
  );
}

async function proxyRequest(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
): Promise<NextResponse> {
  const { path } = await context.params;
  if (!isSafePathSegments(path)) {
    return NextResponse.json(
      {
        error: {
          code: "invalid_proxy_path",
          message: "Invalid upstream API path.",
          details: null,
        },
      },
      { status: 400 },
    );
  }

  const baseUrl = (process.env.AGENTREPLAY_API_URL || DEFAULT_API_URL).replace(/\/+$/, "");
  const upstreamUrl = new URL(`${baseUrl}/${path.map(encodeURIComponent).join("/")}`);
  upstreamUrl.search = request.nextUrl.search;

  const headers = new Headers();
  const contentType = request.headers.get("content-type");
  if (contentType) headers.set("content-type", contentType);
  const accept = request.headers.get("accept");
  if (accept) headers.set("accept", accept);
  const idemKey = request.headers.get("idempotency-key");
  if (idemKey) headers.set("idempotency-key", idemKey);
  const requestId = request.headers.get("x-request-id");
  if (requestId) headers.set("x-request-id", requestId);

  const serverApiKey = process.env.AGENTREPLAY_API_KEY?.trim();
  const overrideApiKey = request.headers.get("x-agentreplay-api-key")?.trim();
  const resolvedApiKey = overrideApiKey || serverApiKey;
  if (resolvedApiKey) {
    headers.set("authorization", `Bearer ${resolvedApiKey}`);
  }

  const hasBody = !["GET", "HEAD"].includes(request.method.toUpperCase());
  const body = hasBody ? await request.arrayBuffer() : undefined;

  try {
    const upstreamResponse = await fetch(upstreamUrl, {
      method: request.method,
      headers,
      body,
      cache: "no-store",
    });

    const responseHeaders = new Headers();
    const upstreamType = upstreamResponse.headers.get("content-type");
    if (upstreamType) responseHeaders.set("content-type", upstreamType);
    const upstreamDisp = upstreamResponse.headers.get("content-disposition");
    if (upstreamDisp) responseHeaders.set("content-disposition", upstreamDisp);
    const upstreamReqId = upstreamResponse.headers.get("x-request-id");
    if (upstreamReqId) responseHeaders.set("x-request-id", upstreamReqId);
    const upstreamSha = upstreamResponse.headers.get("x-artifact-sha256");
    if (upstreamSha) responseHeaders.set("x-artifact-sha256", upstreamSha);
    const upstreamBundleSha = upstreamResponse.headers.get("x-bundle-sha256");
    if (upstreamBundleSha) responseHeaders.set("x-bundle-sha256", upstreamBundleSha);

    const payload = await upstreamResponse.arrayBuffer();
    return new NextResponse(payload, {
      status: upstreamResponse.status,
      headers: responseHeaders,
    });
  } catch (err) {
    return NextResponse.json(
      {
        error: {
          code: "upstream_unreachable",
          message:
            err instanceof Error
              ? `Failed to connect to AgentReplay backend: ${err.message}`
              : "Failed to connect to AgentReplay backend.",
          details: { target: baseUrl },
        },
      },
      { status: 502 },
    );
  }
}

export const GET = proxyRequest;
export const POST = proxyRequest;
export const PUT = proxyRequest;
export const PATCH = proxyRequest;
export const DELETE = proxyRequest;
