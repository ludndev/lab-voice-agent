// Static export served by the API (StaticFiles, html=True) on the same origin.
// No basePath: pages live at /admin/ and /join/. No server feature may be used (API routes,
// Server Actions, middleware/proxy, cookies, redirects/rewrites/headers, dynamic routes
// without generateStaticParams): `next build` fails on them with `output: 'export'`.

/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "export",
  trailingSlash: true, // /admin -> out/admin/index.html
  images: { unoptimized: true },
  reactStrictMode: true,
};

export default nextConfig;
