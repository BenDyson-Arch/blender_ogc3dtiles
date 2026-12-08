'use client';

// The grid of clips at the top of the Videos page (videos.md, raw HTML <div class="clip-grid">), with a button that
// opens the same clips as a gallery: a modal <dialog> about 80% of the window wide, five tiles across on a desktop
// (fewer on narrower screens), and one clip played large when a tile is clicked: it starts by itself, muted. The clips are read from the grid
// the page already renders (each <a href="#clip-..."> holds a <video> and a <span> caption), so videos.md stays the
// one list of clips.
//
// Keys: Esc leaves the large clip for the tiles, and closes the gallery from the tiles; the left and right arrows go
// to the previous and next clip. showModal() makes the rest of the page inert (focus stays in the dialog); focus goes
// back to the button when the gallery closes.
import { useCallback, useEffect, useRef, useState, type ComponentProps, type KeyboardEvent, type MouseEvent } from 'react';
import { ChevronLeft, ChevronRight, LayoutGrid, X } from 'lucide-react';

type Clip = { href: string; src: string; poster?: string; title: string; loop: boolean };

function readClips(grid: HTMLElement | null): Clip[] {
  if (!grid) return [];
  return Array.from(grid.querySelectorAll('a')).flatMap((a) => {
    const v = a.querySelector('video');
    const src = v?.getAttribute('src');
    if (!v || !src) return [];
    return [{
      href: a.getAttribute('href') ?? '',
      src,
      poster: v.getAttribute('poster') ?? undefined,
      title: a.querySelector('span')?.textContent?.trim() || src.split('/').pop() || '',
      // the long clips (the reel, the screen captures) show a still in the grid, the short loops play
      loop: v.hasAttribute('autoplay'),
    }];
  });
}

export function ClipGrid({ children, ...props }: ComponentProps<'div'>) {
  const grid = useRef<HTMLDivElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const [clips, setClips] = useState<Clip[]>([]);
  const [open, setOpen] = useState(false);
  const [current, setCurrent] = useState<number | null>(null);
  const [still, setStill] = useState(false);       // prefers-reduced-motion: posters, no autoplay in the tiles
  const returnTo = useRef<number | null>(null);    // the tile to focus when the large clip is left

  const show = () => {
    setClips(readClips(grid.current));
    setStill(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false);
    setCurrent(null);
    setOpen(true);
    dialog.current?.showModal();
  };
  const close = () => dialog.current?.close();

  // the page behind does not scroll while the gallery is open
  useEffect(() => {
    if (!open) return;
    const html = document.documentElement;
    const before = html.style.overflow;
    html.style.overflow = 'hidden';
    return () => { html.style.overflow = before; };
  }, [open]);

  const play = (i: number) => { returnTo.current = i; setCurrent(i); };
  const step = useCallback((d: number) => {
    setCurrent((c) => {
      if (c === null || clips.length === 0) return c;
      const n = (c + d + clips.length) % clips.length;
      returnTo.current = n;
      return n;
    });
  }, [clips.length]);
  const backToTiles = () => setCurrent(null);

  // focus: the back button when a clip opens, its tile when the tiles come back
  useEffect(() => {
    const d = dialog.current;
    if (!d || !open) return;
    if (current !== null) d.querySelector<HTMLElement>('[data-gallery-back]')?.focus();
    else if (returnTo.current !== null) d.querySelector<HTMLElement>(`[data-gallery-tile="${returnTo.current}"]`)?.focus();
  }, [current === null, open]); // eslint-disable-line react-hooks/exhaustive-deps

  // the large clip starts by itself. The autoplay attribute alone waits until the browser thinks the whole clip
  // will play through, which on a slow connection is long after the first frames are there (and the clip then sat
  // paused on its poster): play() starts it as soon as it can, muted as autoplay requires
  const startLarge = useCallback((v: HTMLVideoElement | null) => {
    if (!v) return;
    v.muted = true;
    v.play().catch(() => { /* refused by the browser, or the clip was left: the controls are there */ });
  }, []);

  const onKeyDown = (e: KeyboardEvent<HTMLDialogElement>) => {
    if (current === null) return;
    if (e.key === 'Escape') { e.preventDefault(); backToTiles(); }       // keeps the dialog open: one level up
    else if (e.key === 'ArrowRight') { e.preventDefault(); step(1); }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); step(-1); }
  };
  // a click on the backdrop (outside the panel) closes
  const onClick = (e: MouseEvent<HTMLDialogElement>) => { if (e.target === dialog.current) close(); };

  const clip = current !== null ? clips[current] : undefined;

  return (
    <>
      <p className="not-prose clip-gallery-open">
        <button ref={opener} type="button" onClick={show} aria-haspopup="dialog">
          <LayoutGrid size={16} aria-hidden="true" />
          Open as a gallery
        </button>
      </p>
      <div ref={grid} {...props}>{children}</div>
      <dialog
        ref={dialog}
        className="not-prose clip-gallery"
        aria-labelledby="clip-gallery-title"
        onClose={() => { setOpen(false); setCurrent(null); returnTo.current = null; opener.current?.focus({ preventScroll: true }); }}
        onKeyDown={onKeyDown}
        onCancel={(e) => { if (current !== null) { e.preventDefault(); backToTiles(); } }}
        onClick={onClick}
      >
        {open && (
          <div className="clip-gallery-panel">
            <div className="clip-gallery-head">
              {clip ? (
                <button type="button" data-gallery-back onClick={backToTiles} className="clip-gallery-btn">
                  <LayoutGrid size={16} aria-hidden="true" />
                  All clips
                </button>
              ) : null}
              <h2 id="clip-gallery-title">
                {clip ? <span className="sr-only">Clip gallery: </span> : 'Clip gallery'}
                {clip ? `${current! + 1} / ${clips.length}` : null}
              </h2>
              <button type="button" onClick={close} className="clip-gallery-btn clip-gallery-close" aria-label="Close the gallery">
                <X size={18} aria-hidden="true" />
              </button>
            </div>
            {clip ? (
              <div className="clip-gallery-player">
                <div className="clip-gallery-stage">
                  <button type="button" className="clip-gallery-btn clip-gallery-nav" onClick={() => step(-1)} aria-label="Previous clip">
                    <ChevronLeft size={22} aria-hidden="true" />
                  </button>
                  <video
                    key={clip.src}
                    ref={startLarge}
                    src={clip.src}
                    poster={clip.poster}
                    controls
                    autoPlay
                    loop
                    muted
                    playsInline
                    preload="auto"
                    onCanPlay={(e) => { if (e.currentTarget.paused && e.currentTarget.currentTime === 0) startLarge(e.currentTarget); }}
                  />
                  <button type="button" className="clip-gallery-btn clip-gallery-nav" onClick={() => step(1)} aria-label="Next clip">
                    <ChevronRight size={22} aria-hidden="true" />
                  </button>
                </div>
                <p className="clip-gallery-caption" aria-live="polite">
                  <strong>{clip.title}</strong>
                  {clip.href ? (
                    <a href={clip.href} onClick={close}>Caption and settings on the page</a>
                  ) : null}
                </p>
                <p className="clip-gallery-hint">Left and right arrows: previous and next clip. Esc: back to all clips.</p>
              </div>
            ) : (
              <ul className="clip-gallery-grid">
                {clips.map((c, i) => (
                  <li key={c.src}>
                    <button type="button" data-gallery-tile={i} onClick={() => play(i)}>
                      <video
                        src={c.src}
                        poster={c.poster}
                        muted
                        playsInline
                        loop
                        autoPlay={c.loop && !still}
                        preload={c.loop && !still ? 'metadata' : 'none'}
                        aria-hidden="true"
                        tabIndex={-1}
                      />
                      <span>{c.title}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </dialog>
    </>
  );
}
