// The design tokens. Read twice: by the Tailwind script in development, and by
// the Tailwind build in the Dockerfile, which writes static/site.css.
const theme = {
  extend: {
    colors: {
      // "Obsidian & Gold" editorial system. The older chain-* palette is
      // gone — every page is on these tokens now.
      obsidian: "#090909",
      ink: "#131410",
      charcoal: "#151515",
      "charcoal-high": "#1c1c18",
      ivory: "#f1eee7",
      "ivory-dim": "#c4c7c7",
      antique: "#d6a21a",
      burgundy: "#5c0715",
      // Legible error text on obsidian; the burgundy itself is too dark.
      "burgundy-light": "#e08e9a",
    },
    fontFamily: {
      display: ['"Bodoni Moda"', 'Georgia', 'serif'],
      body: ['"Hanken Grotesk"', 'system-ui', 'sans-serif'],
    },
    letterSpacing: { caps: '0.15em' },
    spacing: { gutter: '24px', 'section-gap': '160px' },
  },
};

if (typeof module === 'undefined') {
  tailwind.config = { theme };
} else {
  // .py too: form fields and item badges carry their classes in Python.
  module.exports = { content: ['./*/templates/**/*.html', './*/*.py'], theme };
}
