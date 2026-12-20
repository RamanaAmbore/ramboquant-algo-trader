<script>
  // Standard public-page <head>: title, description, Open Graph and Twitter
  // card tags. Single source for the brand image/site-name constants.
  // Page-specific extras (JSON-LD, canonical) stay in the page's own
  // <svelte:head>.
  let { title, description, path } = $props();
  const SITE = 'https://ramboq.com';
  const IMG = `${SITE}/og-image-thumb.png?v=2`;
  const IMG_ALT = 'RamboQuant Analytics brand mark — teal bull inside a champagne-gold ring on a dark teal background.';
</script>

<svelte:head>
  <title>{title}</title>
  <meta name="description" content={description} />

  <!-- Open Graph -->
  <meta property="og:title" content={title} />
  <meta property="og:description" content={description} />
  <meta property="og:url" content={SITE + path} />
  <meta property="og:type" content="website" />
  <meta property="og:image" content={IMG} />
  <meta property="og:image:width" content="600" />
  <meta property="og:image:height" content="600" />
  <meta property="og:image:alt" content={IMG_ALT} />
  <meta property="og:site_name" content="RamboQuant Analytics" />

  <!-- Twitter -->
  <meta name="twitter:card" content="summary" />
  <meta name="twitter:title" content={title} />
  <meta name="twitter:description" content={description} />
  <meta name="twitter:image" content={IMG} />
  <meta name="twitter:image:alt" content={IMG_ALT} />
</svelte:head>
