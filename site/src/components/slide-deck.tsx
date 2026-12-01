'use client';

// One slide deck, live in the page at 16:9, as on Terrain Viewer's docs: the published open-slide deck (slides/,
// deployed beside this site under /slides/) in an iframe, with its pages down the side, the current one large and
// Present at the top. Same origin, so its keys work once it has focus (click it, then the arrows); F asks for full
// screen from inside, which allow="fullscreen" permits. loading="lazy": a deck below the fold loads only when
// scrolled near. Under it: full screen for the frame, the deck alone in a new tab (where P opens the presenter
// window) and the PDF. The pages write it as raw HTML, <iframe src="/slides/s/<deck>/" title="...">, which
// components/mdx.tsx hands here.
import { useRef } from 'react';
import { basePath } from '@/lib/shared';

const PDF = 'https://github.com/Iconem/blender_ogc3dtiles/releases/download/slide-decks';
const linkClass = 'font-medium underline underline-offset-4 decoration-fd-primary/40 hover:decoration-fd-primary text-fd-foreground';

export function SlideDeckEmbed({ deck, title }: { deck: string; title?: string }) {
  const frame = useRef<HTMLIFrameElement>(null);
  const href = `${basePath}/slides/s/${deck}/`;
  const fullscreen = () => {
    const f = frame.current;
    if (!f) return;
    f.requestFullscreen?.().then(() => f.focus()).catch(() => window.open(href, '_blank', 'noopener'));
  };
  return (
    <div className="not-prose my-4">
      <div className="relative w-full overflow-hidden rounded-lg border bg-black" style={{ aspectRatio: '16 / 9' }}>
        <iframe
          ref={frame}
          src={href}
          title={title ?? `${deck} slide deck`}
          loading="lazy"
          allow="fullscreen"
          allowFullScreen
          className="absolute inset-0 h-full w-full border-0"
        />
      </div>
      <p className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-sm text-fd-muted-foreground">
        <span>click the deck, then the arrows; Present plays it full screen</span>
        <button type="button" className={linkClass} onClick={fullscreen}>full screen</button>
        <a className={linkClass} href={href} target="_blank" rel="noopener">open in a new tab</a>
        <a className={linkClass} href={`${PDF}/${deck}.pdf`}>PDF</a>
      </p>
    </div>
  );
}
