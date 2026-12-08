// A single-level facet for a long tail of terms (#143): the Subject, Place,
// Language (#144) and Creator (#145) facets. The heading, chips, text box and
// rows come from Facet (facet.js); this lays the rows out as one list,
// most-used first: ordered by the count each row displays, so when other
// facets narrow the counts (the images facet does by default) the list is
// re-sorted to match.
//
// Most subject terms are used by a single book, so listing them all would bury
// the useful ones. With the text box empty, only the terms used by at least
// `data-min` works are shown (plus any that are ticked, so a selection from the
// URL or from a search stays visible); typing searches every term. The
// threshold is on the overall counts, not the ones narrowed by other facets,
// so the list doesn't change shape as other facets change. Terms that would
// leave no works given the other facets' selections are hidden either way.

import { Facet, el } from "./facet.js";

export class FlatFacet extends Facet {
  #hint;
  #ul;

  get min() { return Number(this.dataset.min) || 0; }

  buildList(list, tree) {
    const concepts = tree.categories
      .flatMap((category) => category.concepts)
      .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
    this.#hint = el("p", { className: "facet-hint" });
    this.#ul = el("ul", {}, ...concepts.map((concept) => this.row(concept)));
    list.append(this.#ul, this.#hint);
    list.classList.add("facet-list-flat");
  }

  syncList() { this.#filter(); }
  narrow() {
    this.#sort();
    this.#filter();
  }

  // Most works first by the displayed count, then alphabetical. The rows are
  // re-appended only when the order has changed, which keeps typing cheap.
  #sort() {
    const rows = [...this.rows.values()]
      .sort((a, b) => b.shown - a.shown || a.label.localeCompare(b.label));
    const current = this.#ul.children;
    if (rows.every((row, i) => current[i] === row.li)) return;
    this.#ul.append(...rows.map((row) => row.li));
  }

  #filter() {
    // Every typed word must occur in the label, in any order, so "johanna
    // drucker" finds "Drucker, Johanna, 1952-".
    const words = this.query.split(/[\s,]+/).filter(Boolean);
    const min = this.min;
    let shown = 0;
    let rest = 0;
    for (const row of this.rows.values()) {
      const visible = !row.empty && (words.length
        ? words.every((word) => row.label.toLowerCase().includes(word))
        : row.count >= min || row.box.checked);
      row.li.hidden = !visible;
      if (visible) shown += 1;
      else if (!row.empty) rest += 1;
    }
    // `data-noun` names the rows in the hint ("creators"); "terms" otherwise.
    const noun = this.dataset.noun || "terms";
    if (words.length) this.#hint.textContent = shown ? "" : `No matching ${noun}.`;
    else this.#hint.textContent = rest ? `${rest} less-used ${noun}: type above to find them.` : "";
    this.#hint.hidden = !this.#hint.textContent;
  }
}
