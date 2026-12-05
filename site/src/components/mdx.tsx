import defaultMdxComponents from 'fumadocs-ui/mdx';
import { ImageZoom } from 'fumadocs-ui/components/image-zoom';
import type { MDXComponents } from 'mdx/types';
import { Mermaid } from '@/components/mermaid';
import { SlideDeckEmbed } from '@/components/slide-deck';
import { ClipGrid } from '@/components/clip-gallery';
import { basePath } from '@/lib/shared';

const withBase = (src: unknown) =>
  typeof src === 'string' && src.startsWith('/') && !src.startsWith(`${basePath}/`) ? `${basePath}${src}` : (src as string | undefined);

export function getMDXComponents(components?: MDXComponents) {
  return {
    ...defaultMdxComponents,
    // every screenshot opens full size on click. Images are authored as /img/... and left as such by the remark-image
    // plugin (useImport: false in source.config.ts): the basePath goes in here, since next/image leaves a plain string
    // src alone.
    img: ({ src, ...props }) => {
      // the cover of a slide deck (docs/img/slides-<deck>.jpg) opens that deck, on this site, in a new tab, instead
      // of zooming
      const deck = typeof src === 'string' ? /\/slides-([a-z0-9-]+)\.jpg$/.exec(src)?.[1] : undefined;
      if (deck) {
        return (
          <a href={`${basePath}/slides/s/${deck}/`} target="_blank" rel="noopener" title="Open the slide deck in a new tab">
            <img {...(props as React.ComponentProps<'img'>)} src={withBase(src)} style={{ borderRadius: 8, width: '100%', height: 'auto', margin: 0 }} />
          </a>
        );
      }
      return (
      <ImageZoom
        {...(props as React.ComponentProps<typeof ImageZoom>)}
        src={typeof src === 'string' && src.startsWith('/') && !src.startsWith(`${basePath}/`) ? `${basePath}${src}` : (src as string)}
      />
      );
    },
    // the clips of the Videos page (/video/..., copied into public/ like the screenshots): same basePath fix as img
    video: ({ src, poster, ...props }: React.ComponentProps<'video'>) => (
      <video {...props} src={withBase(src)} poster={withBase(poster)} />
    ),
    // the grid of clips of the Videos page (<div class="clip-grid">, raw HTML): the same grid, with a button that opens
    // it as a gallery (clip-gallery.tsx). Every other div stays a div.
    div: (props: React.ComponentProps<'div'>) =>
      typeof props.className === 'string' && props.className.split(/\s+/).includes('clip-grid') ? <ClipGrid {...props} /> : <div {...props} />,
    // a deck written in a page as raw HTML, <iframe src="/slides/s/<deck>/" title="...">: live in the page (slide-deck.tsx)
    iframe: ({ src, title, ...props }: React.ComponentProps<'iframe'>) => {
      const deck = typeof src === 'string' ? /^\/slides\/s\/([a-z0-9-]+)\/?$/.exec(src)?.[1] : undefined;
      return deck ? <SlideDeckEmbed deck={deck} title={title} /> : <iframe {...props} src={withBase(src)} title={title} />;
    },
    Mermaid,
    ...components,
  } satisfies MDXComponents;
}

export const useMDXComponents = getMDXComponents;
