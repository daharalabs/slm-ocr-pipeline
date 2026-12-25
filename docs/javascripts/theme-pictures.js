// A figure drawn once for each theme is chosen with <picture>, which follows
// the reader's system. This makes it follow the site's own light and dark
// switch too.
(() => {
  const follow = () => {
    const shown =
      document.body.getAttribute("data-md-color-scheme") === "slate" ? "dark" : "light";
    for (const source of document.querySelectorAll("picture source")) {
      source.dataset.theme ??= /prefers-color-scheme:\s*(dark|light)/.exec(source.media)?.[1] ?? "";
      if (source.dataset.theme) {
        source.media = source.dataset.theme === shown ? "all" : "not all";
      }
    }
  };
  new MutationObserver(follow).observe(document.body, {
    attributeFilter: ["data-md-color-scheme"],
  });
  follow();
})();
