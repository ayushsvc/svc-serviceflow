"use client";

import { useEffect, useRef } from "react";

// Only for HTML the API has already sanitised (ticket descriptions & followups are sanitised server-side on write).
export function SafeHtml({
  html,
  className,
  headers,
}: {
  html: string;
  className?: string;
  headers?: Record<string, string>;
}) {
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const auth = headers?.Authorization;
    if (!auth) return;

    const imgs = Array.from(container.querySelectorAll<HTMLImageElement>('img[src^="/api/v1/tickets/"]'));
    if (!imgs.length) return;

    let cancelled = false;
    const objectUrls: string[] = [];

    for (const img of imgs) {
      const apiSrc = img.getAttribute("src");
      if (!apiSrc || apiSrc.startsWith("blob:")) continue;
      void fetch(apiSrc, { headers })
        .then((res) => (res.ok ? res.blob() : null))
        .then((blob) => {
          if (!blob || cancelled) return;
          const url = URL.createObjectURL(blob);
          objectUrls.push(url);
          img.src = url;
        })
        .catch(() => {});
    }

    return () => {
      cancelled = true;
      for (const url of objectUrls) {
        URL.revokeObjectURL(url);
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [html, headers?.Authorization]);

  return <div ref={containerRef} className={className} dangerouslySetInnerHTML={{ __html: html }} />;
}
