/**
 * Shared Node 22 DOM mock helper for HUGUR Desktop UI unit tests.
 *
 * Implements lightweight browser DOM primitives without external dependencies:
 * - `.dataset` proxy synchronized bidirectionally with `data-*` attributes
 * - `classList` (`add`, `remove`, `toggle`, `contains`, `toString`)
 * - Attributes (`setAttribute`, `getAttribute`, `removeAttribute`, `hasAttribute`)
 * - Tree operations (`appendChild`, `insertBefore`, `removeChild`, `remove`, `replaceChildren`, `normalize`)
 * - Querying (`querySelector`, `querySelectorAll`, `getElementById`, `closest`, `matches`)
 * - Event listeners (`addEventListener`, `removeEventListener`, `dispatchEvent`)
 * - `DocumentFragment` (`nodeType: 11`) and `TextNode` (`nodeType: 3`)
 * - Focus tracking (`document.activeElement`, `el.focus()`, `el.blur()`)
 */

"use strict";

function camelToKebab(prop) {
  return String(prop).replace(/[A-Z]/g, (m) => `-${m.toLowerCase()}`);
}

function kebabToCamel(attr) {
  return String(attr).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
}

function createClassList(el) {
  const getSet = () =>
    new Set(
      String(el._className || "")
        .split(/\s+/)
        .filter(Boolean)
    );
  const sync = (set) => {
    el._className = Array.from(set).join(" ");
  };

  return {
    add(...tokens) {
      const set = getSet();
      for (const token of tokens) {
        if (token) set.add(String(token));
      }
      sync(set);
    },
    remove(...tokens) {
      const set = getSet();
      for (const token of tokens) {
        set.delete(String(token));
      }
      sync(set);
    },
    toggle(token, force) {
      const t = String(token);
      const set = getSet();
      const shouldAdd = force === undefined ? !set.has(t) : Boolean(force);
      if (shouldAdd) set.add(t);
      else set.delete(t);
      sync(set);
      return shouldAdd;
    },
    contains(token) {
      return getSet().has(String(token));
    },
    item(idx) {
      return Array.from(getSet())[idx] ?? null;
    },
    get length() {
      return getSet().size;
    },
    toString() {
      return el._className || "";
    },
    [Symbol.iterator]() {
      return getSet()[Symbol.iterator]();
    },
  };
}

function createDatasetProxy(el) {
  return new Proxy(Object.create(null), {
    get(_target, prop) {
      if (typeof prop !== "string") return undefined;
      const attr = `data-${camelToKebab(prop)}`;
      return el._attributes.has(attr) ? el._attributes.get(attr) : undefined;
    },
    set(_target, prop, value) {
      if (typeof prop !== "string") return false;
      const attr = `data-${camelToKebab(prop)}`;
      el._attributes.set(attr, String(value));
      return true;
    },
    deleteProperty(_target, prop) {
      if (typeof prop !== "string") return false;
      const attr = `data-${camelToKebab(prop)}`;
      el._attributes.delete(attr);
      return true;
    },
    has(_target, prop) {
      if (typeof prop !== "string") return false;
      const attr = `data-${camelToKebab(prop)}`;
      return el._attributes.has(attr);
    },
    ownKeys() {
      const keys = [];
      for (const attr of el._attributes.keys()) {
        if (attr.startsWith("data-")) {
          keys.push(kebabToCamel(attr.slice(5)));
        }
      }
      return keys;
    },
    getOwnPropertyDescriptor(_target, prop) {
      if (typeof prop !== "string") return undefined;
      const attr = `data-${camelToKebab(prop)}`;
      if (!el._attributes.has(attr)) return undefined;
      return {
        enumerable: true,
        configurable: true,
        writable: true,
        value: el._attributes.get(attr),
      };
    },
  });
}

function matchesSimpleSelector(el, selector) {
  if (!el || el.nodeType !== 1 || !selector) return false;
  const trimmed = String(selector).trim();
  if (!trimmed) return false;
  if (trimmed === "*") return true;

  // Support comma-separated selector lists
  if (trimmed.includes(",")) {
    return trimmed.split(",").some((part) => matchesSimpleSelector(el, part));
  }

  // Support descendant combinator (space) by checking last segment against el and ancestors for prefix
  const parts = trimmed.split(/\s+/).filter(Boolean);
  if (parts.length > 1) {
    const leaf = parts[parts.length - 1];
    if (!matchesSingleCompound(el, leaf)) return false;
    let anc = el.parentNode;
    let idx = parts.length - 2;
    while (anc && idx >= 0) {
      if (matchesSingleCompound(anc, parts[idx])) {
        idx -= 1;
      }
      anc = anc.parentNode;
    }
    return idx < 0;
  }

  return matchesSingleCompound(el, parts[0]);
}

function matchesSingleCompound(el, compound) {
  if (!el || el.nodeType !== 1) return false;
  let rest = String(compound).trim();
  if (!rest) return false;

  // Parse attribute selectors: [attr], [attr="val"], [attr='val'], [attr=val]
  const attrRegex = /\[([^\]=]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\]]*)))?\]/g;
  let m;
  while ((m = attrRegex.exec(rest)) !== null) {
    const attrName = m[1].trim();
    const expected = m[2] ?? m[3] ?? m[4];
    if (expected === undefined) {
      if (!el.hasAttribute(attrName)) return false;
    } else {
      const actual = el.getAttribute(attrName);
      if (actual !== expected) return false;
    }
  }
  rest = rest.replace(attrRegex, "");

  // Parse pseudo-classes like :not(...)
  const notRegex = /:not\(([^)]+)\)/g;
  while ((m = notRegex.exec(rest)) !== null) {
    if (matchesSingleCompound(el, m[1])) return false;
  }
  rest = rest.replace(notRegex, "");

  // Parse tag, #id, .class tokens
  const tokenRegex = /(#[A-Za-z0-9_-]+|\.[A-Za-z0-9_-]+|^[A-Za-z0-9_-]+)/g;
  const tokens = rest.match(tokenRegex) || [];
  for (const tok of tokens) {
    if (tok.startsWith("#")) {
      if (el.id !== tok.slice(1)) return false;
    } else if (tok.startsWith(".")) {
      if (!el.classList.contains(tok.slice(1))) return false;
    } else {
      if (el.tagName !== tok.toUpperCase()) return false;
    }
  }
  return true;
}

class MockTextNode {
  constructor(text, ownerDocument = null) {
    this.nodeType = 3;
    this.nodeName = "#text";
    this.data = String(text ?? "");
    this.parentNode = null;
    this.ownerDocument = ownerDocument;
  }

  get nodeValue() {
    return this.data;
  }

  set nodeValue(v) {
    this.data = String(v ?? "");
  }

  get textContent() {
    return this.data;
  }

  set textContent(v) {
    this.data = String(v ?? "");
  }

  remove() {
    if (this.parentNode) {
      this.parentNode.removeChild(this);
    }
  }
}

class MockDocumentFragment {
  constructor(ownerDocument = null) {
    this.nodeType = 11;
    this.nodeName = "#document-fragment";
    this.childNodes = [];
    this.parentNode = null;
    this.ownerDocument = ownerDocument;
  }

  get children() {
    return this.childNodes.filter((n) => n.nodeType === 1);
  }

  get firstChild() {
    return this.childNodes[0] || null;
  }

  get lastChild() {
    return this.childNodes[this.childNodes.length - 1] || null;
  }

  appendChild(node) {
    if (!node) return node;
    if (node.nodeType === 11) {
      for (const ch of node.childNodes.slice()) {
        this.appendChild(ch);
      }
      return node;
    }
    if (node.parentNode) {
      node.parentNode.removeChild(node);
    }
    node.parentNode = this;
    this.childNodes.push(node);
    return node;
  }

  removeChild(node) {
    const idx = this.childNodes.indexOf(node);
    if (idx !== -1) {
      this.childNodes.splice(idx, 1);
      node.parentNode = null;
    }
    return node;
  }
}

class MockElement {
  constructor(tagName = "div", ownerDocument = null) {
    this.nodeType = 1;
    this.tagName = String(tagName).toUpperCase();
    this.nodeName = this.tagName;
    this.ownerDocument = ownerDocument;
    this.parentNode = null;
    this.childNodes = [];
    this._attributes = new Map();
    this._listeners = new Map();
    this._className = "";
    this._innerHTML = "";
    this._textContent = "";
    this.style = {
      setProperty(k, v) {
        this[k] = String(v);
      },
      removeProperty(k) {
        delete this[k];
      },
    };
    this.disabled = false;
    this.hidden = false;
    this.value = "";
    this.type = "";
    this.title = "";
    this.tabIndex = -1;
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.clientHeight = 0;
    this.classList = createClassList(this);
    this.dataset = createDatasetProxy(this);
  }

  get id() {
    return this._attributes.get("id") || "";
  }

  set id(v) {
    const str = String(v ?? "");
    if (str) this._attributes.set("id", str);
    else this._attributes.delete("id");
  }

  get className() {
    return this._className;
  }

  set className(v) {
    this._className = String(v ?? "");
  }

  get children() {
    return this.childNodes.filter((n) => n.nodeType === 1);
  }

  get firstChild() {
    return this.childNodes[0] || null;
  }

  get lastChild() {
    return this.childNodes[this.childNodes.length - 1] || null;
  }

  get firstElementChild() {
    return this.children[0] || null;
  }

  get lastElementChild() {
    const kids = this.children;
    return kids[kids.length - 1] || null;
  }

  get nextSibling() {
    if (!this.parentNode) return null;
    const idx = this.parentNode.childNodes.indexOf(this);
    return idx >= 0 ? this.parentNode.childNodes[idx + 1] || null : null;
  }

  get previousSibling() {
    if (!this.parentNode) return null;
    const idx = this.parentNode.childNodes.indexOf(this);
    return idx > 0 ? this.parentNode.childNodes[idx - 1] || null : null;
  }

  get isConnected() {
    if (this._isConnectedOverride !== undefined) return this._isConnectedOverride;
    let cur = this;
    while (cur) {
      if (this.ownerDocument && (cur === this.ownerDocument.body || cur === this.ownerDocument.documentElement)) {
        return true;
      }
      cur = cur.parentNode;
    }
    return false;
  }

  set isConnected(v) {
    this._isConnectedOverride = Boolean(v);
  }

  get textContent() {
    if (this.childNodes.length > 0) {
      return this.childNodes.map((n) => n.textContent || "").join("");
    }
    return this._textContent;
  }

  set textContent(v) {
    const str = String(v ?? "");
    for (const ch of this.childNodes) {
      ch.parentNode = null;
    }
    this.childNodes = [];
    this._innerHTML = "";
    this._textContent = str;
    if (str.length > 0) {
      const tn = new MockTextNode(str, this.ownerDocument);
      tn.parentNode = this;
      this.childNodes.push(tn);
    }
  }

  get innerHTML() {
    return this._innerHTML;
  }

  set innerHTML(v) {
    this._innerHTML = String(v ?? "");
    this._textContent = "";
    if (!this._innerHTML) {
      for (const ch of this.childNodes) {
        ch.parentNode = null;
      }
      this.childNodes = [];
    }
  }

  setAttribute(name, value) {
    const key = String(name);
    const val = String(value);
    if (key === "class") {
      this._className = val;
    } else if (key === "disabled") {
      this.disabled = true;
    } else if (key === "hidden") {
      this.hidden = true;
    } else if (key === "tabindex") {
      this.tabIndex = Number(val);
    }
    this._attributes.set(key, val);
  }

  getAttribute(name) {
    const key = String(name);
    if (key === "class") return this._className || null;
    return this._attributes.has(key) ? this._attributes.get(key) : null;
  }

  hasAttribute(name) {
    const key = String(name);
    if (key === "class") return Boolean(this._className);
    return this._attributes.has(key);
  }

  removeAttribute(name) {
    const key = String(name);
    if (key === "class") this._className = "";
    if (key === "disabled") this.disabled = false;
    if (key === "hidden") this.hidden = false;
    this._attributes.delete(key);
  }

  appendChild(node) {
    if (!node) return node;
    if (node.nodeType === 11) {
      for (const ch of node.childNodes.slice()) {
        this.appendChild(ch);
      }
      return node;
    }
    if (node.parentNode) {
      node.parentNode.removeChild(node);
    }
    node.parentNode = this;
    this.childNodes.push(node);
    return node;
  }

  insertBefore(newNode, refNode) {
    if (!refNode) return this.appendChild(newNode);
    if (newNode.nodeType === 11) {
      for (const ch of newNode.childNodes.slice()) {
        this.insertBefore(ch, refNode);
      }
      return newNode;
    }
    if (newNode.parentNode) {
      newNode.parentNode.removeChild(newNode);
    }
    const idx = this.childNodes.indexOf(refNode);
    if (idx === -1) {
      return this.appendChild(newNode);
    }
    newNode.parentNode = this;
    this.childNodes.splice(idx, 0, newNode);
    return newNode;
  }

  removeChild(node) {
    const idx = this.childNodes.indexOf(node);
    if (idx !== -1) {
      this.childNodes.splice(idx, 1);
      node.parentNode = null;
    }
    return node;
  }

  remove() {
    if (this.parentNode) {
      this.parentNode.removeChild(this);
    }
  }

  replaceChildren(...nodes) {
    for (const ch of this.childNodes) {
      ch.parentNode = null;
    }
    this.childNodes = [];
    for (const n of nodes) {
      if (typeof n === "string") {
        this.appendChild(new MockTextNode(n, this.ownerDocument));
      } else if (n) {
        this.appendChild(n);
      }
    }
  }

  normalize() {
    const merged = [];
    for (const node of this.childNodes) {
      if (node.nodeType === 3) {
        if (!node.data) {
          node.parentNode = null;
          continue;
        }
        const prev = merged[merged.length - 1];
        if (prev && prev.nodeType === 3) {
          prev.data += node.data;
          node.parentNode = null;
        } else {
          merged.push(node);
        }
      } else {
        if (typeof node.normalize === "function") node.normalize();
        merged.push(node);
      }
    }
    this.childNodes = merged;
  }

  contains(other) {
    let cur = other;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentNode;
    }
    return false;
  }

  matches(selector) {
    return matchesSimpleSelector(this, selector);
  }

  closest(selector) {
    let cur = this;
    while (cur) {
      if (cur.nodeType === 1 && matchesSimpleSelector(cur, selector)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }

  querySelectorAll(selector) {
    const results = [];
    const walk = (node) => {
      for (const ch of node.childNodes) {
        if (ch.nodeType === 1) {
          if (matchesSimpleSelector(ch, selector)) results.push(ch);
          walk(ch);
        }
      }
    };
    walk(this);
    return results;
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }

  addEventListener(type, fn) {
    if (!this._listeners.has(type)) {
      this._listeners.set(type, new Set());
    }
    this._listeners.get(type).add(fn);
  }

  removeEventListener(type, fn) {
    const set = this._listeners.get(type);
    if (set) set.delete(fn);
  }

  dispatchEvent(event) {
    const ev = event || { type: "" };
    if (!ev.target) ev.target = this;
    ev.currentTarget = this;
    const set = this._listeners.get(ev.type);
    if (set) {
      for (const fn of Array.from(set)) {
        fn.call(this, ev);
      }
    }
    return true;
  }

  click() {
    if (this.disabled) return;
    this.dispatchEvent({
      type: "click",
      target: this,
      preventDefault() {},
      stopPropagation() {},
    });
  }

  focus() {
    if (this.ownerDocument) {
      this.ownerDocument.activeElement = this;
    }
    this.dispatchEvent({ type: "focus", target: this });
  }

  blur() {
    if (this.ownerDocument && this.ownerDocument.activeElement === this) {
      this.ownerDocument.activeElement = this.ownerDocument.body;
    }
    this.dispatchEvent({ type: "blur", target: this });
  }

  scrollIntoView() {}

  getBoundingClientRect() {
    return { top: 0, left: 0, bottom: 32, right: 120, width: 120, height: 32 };
  }
}

class MockDocument {
  constructor() {
    this.nodeType = 9;
    this.documentElement = new MockElement("html", this);
    this.head = new MockElement("head", this);
    this.body = new MockElement("body", this);
    this.documentElement.appendChild(this.head);
    this.documentElement.appendChild(this.body);
    this.activeElement = this.body;
    this.hidden = false;
    this.visibilityState = "visible";
    this._listeners = new Map();
    this._idRegistry = new Map();
  }

  createElement(tagName) {
    return new MockElement(tagName, this);
  }

  createElementNS(_ns, tagName) {
    return new MockElement(tagName, this);
  }

  createTextNode(text) {
    return new MockTextNode(text, this);
  }

  createDocumentFragment() {
    return new MockDocumentFragment(this);
  }

  registerElement(el) {
    if (el && el.id) {
      this._idRegistry.set(el.id, el);
    }
    return el;
  }

  getElementById(id) {
    if (this._idRegistry.has(id)) {
      return this._idRegistry.get(id);
    }
    return this.documentElement.querySelector(`#${id}`);
  }

  querySelector(selector) {
    return this.documentElement.querySelector(selector);
  }

  querySelectorAll(selector) {
    return this.documentElement.querySelectorAll(selector);
  }

  addEventListener(type, fn) {
    if (!this._listeners.has(type)) {
      this._listeners.set(type, new Set());
    }
    this._listeners.get(type).add(fn);
  }

  removeEventListener(type, fn) {
    const set = this._listeners.get(type);
    if (set) set.delete(fn);
  }

  dispatchEvent(event) {
    const ev = event || { type: "" };
    const set = this._listeners.get(ev.type);
    if (set) {
      for (const fn of Array.from(set)) {
        fn.call(this, ev);
      }
    }
    return true;
  }
}

function createMockDocument() {
  return new MockDocument();
}

function createMockElement(tagName = "div", doc = null) {
  return new MockElement(tagName, doc);
}

/**
 * Helper for tools/test_*_js.js suites that need to run both under `node --test`
 * and when invoked directly with `--case <name>` by legacy Python unittest wrappers.
 */
function parseCaseArg(argv = process.argv.slice(2)) {
  const idx = argv.indexOf("--case");
  if (idx !== -1 && idx + 1 < argv.length) {
    return argv[idx + 1];
  }
  return null;
}

module.exports = {
  MockElement,
  MockTextNode,
  MockDocumentFragment,
  MockDocument,
  createClassList,
  createDatasetProxy,
  createMockDocument,
  createMockElement,
  matchesSimpleSelector,
  parseCaseArg,
};
