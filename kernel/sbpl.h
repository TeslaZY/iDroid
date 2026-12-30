// SPDX-License-Identifier: GPL-3.0-or-later

// The file-write rules of a sandbox profile given to sandbox-exec (-p TEXT or -f FILE, its
// -D parameters): what ikernel enforces of such a profile (sandbox.cpp: write_denied). The
// profile language (SBPL) is read as its published examples and Apple's sandbox-exec(1)
// manual describe it; no code of Apple's. Pure, for tests/host/sbpltest.cpp.
//
// Kept: (allow|deny OPERATION... FILTER...) rules whose operations include file-write* or
// file* (or default, which covers every operation), filtered by (literal P),
// (subpath P), (prefix P) and (regex #"RE") or (require-any FILTER...), P a string,
// (param "NAME") or (string-append ...). ikernel's checks ask only whether an operation
// writes, not which write it is, so a rule naming only some writes (file-write-mode,
// file-write-data, ...) is left out and counted (unsupported): taken for file-write* it would
// deny or allow the others too. So is a rule with any other filter; everything not about writes: reads, the network, Mach
// lookups and the rest are not enforced here.
//
// A write to a path: the last rule with a filter that matches it decides; with none, the
// last unfiltered file-write rule; with none, the last default rule; with none, allowed.
// So Homebrew's profile (allow file-write* (subpath its-folder)) ... (deny file-write*
// (literal its-brew)) ... (deny file-write*) ... (allow default) lets its folders be
// written, and nothing else.
#pragma once

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace idroid::sbpl {

enum class Kind : uint8_t { kLiteral, kSubpath, kPrefix, kRegex };

struct Filter {
  Kind kind;
  std::string arg;
};

struct Rule {
  bool allow = false;
  bool is_default = false;      // (allow|deny default): no file-write operation named
  std::vector<Filter> any;      // matches when one does; empty: unfiltered
};

struct Policy {
  std::vector<Rule> rules;
  int unsupported = 0;          // write rules left out: a filter not understood
};

using Params = std::vector<std::pair<std::string, std::string>>;

namespace detail {

// A regex of the kind profiles use, matched without recursion: literal characters, ., [...]
// and [^...] (ranges, backslash escapes), each with ?, * or +, ^ at the start and $ at the
// end. Anything else (groups, alternation, counts, backreferences) is not compiled.
struct Atom {
  bool set[256] = {};
  char quant = 0;  // 0 (once), '?', '*', '+'
};

struct Regex {
  std::vector<Atom> atoms;
  bool start = false, end = false;
};

inline bool compile(std::string_view p, Regex* re) {
  size_t i = 0, n = p.size();
  if (i < n && p[i] == '^') { re->start = true; ++i; }
  if (n > i && p[n - 1] == '$' && (n < 2 || p[n - 2] != '\\')) { re->end = true; --n; }
  while (i < n) {
    Atom a;
    char c = p[i++];
    if (c == '(' || c == ')' || c == '|' || c == '{' || c == '}' || c == '^' || c == '$') return false;
    if (c == '*' || c == '+' || c == '?') return false;
    if (c == '.') {
      for (bool& b : a.set) b = true;
    } else if (c == '\\') {
      if (i >= n) return false;
      char e = p[i++];
      if ((e >= 'a' && e <= 'z') || (e >= 'A' && e <= 'Z') || (e >= '0' && e <= '9')) return false;  // \d, \1, ...
      a.set[static_cast<unsigned char>(e)] = true;
    } else if (c == '[') {
      bool negate = i < n && p[i] == '^';
      if (negate) ++i;
      bool first = true, closed = false;
      while (i < n) {
        char x = p[i++];
        if (x == ']' && !first) { closed = true; break; }
        first = false;
        if (x == '[') return false;  // [:class:]
        if (x == '\\') {
          if (i >= n) return false;
          x = p[i++];
        }
        unsigned char lo = static_cast<unsigned char>(x), hi = lo;
        if (i + 1 < n && p[i] == '-' && p[i + 1] != ']') {
          char y = p[i + 1];
          i += 2;
          if (y == '\\') {
            if (i >= n) return false;
            y = p[i++];
          }
          hi = static_cast<unsigned char>(y);
          if (hi < lo) return false;
        }
        for (unsigned v = lo; v <= hi; ++v) a.set[v] = true;
      }
      if (!closed) return false;
      if (negate)
        for (bool& b : a.set) b = !b;
    } else {
      a.set[static_cast<unsigned char>(c)] = true;
    }
    if (i < n && (p[i] == '*' || p[i] == '+' || p[i] == '?')) a.quant = p[i++];
    re->atoms.push_back(a);
  }
  return true;
}

// States: the atom next to match (atoms.size(): all matched). Optional atoms (?, *) are
// stepped over without a character.
inline void closure(const Regex& re, std::vector<char>& s) {
  for (size_t i = 0; i < re.atoms.size(); ++i)
    if (s[i] && (re.atoms[i].quant == '?' || re.atoms[i].quant == '*')) s[i + 1] = 1;
}

inline bool match_from(const Regex& re, std::string_view s, size_t from) {
  size_t n = re.atoms.size();
  std::vector<char> cur(n + 1, 0), next(n + 1, 0);
  cur[0] = 1;
  closure(re, cur);
  for (size_t k = from;; ++k) {
    if (cur[n] && (!re.end || k == s.size())) return true;
    if (k == s.size()) return false;
    unsigned char c = static_cast<unsigned char>(s[k]);
    bool any = false;
    std::fill(next.begin(), next.end(), 0);
    for (size_t i = 0; i < n; ++i) {
      if (!cur[i] || !re.atoms[i].set[c]) continue;
      next[i + 1] = 1;
      if (re.atoms[i].quant == '*' || re.atoms[i].quant == '+') next[i] = 1;
      any = true;
    }
    if (!any) return false;
    closure(re, next);
    cur.swap(next);
  }
}

}  // namespace detail

// Whether `re` (as compiled: valid_regex) matches somewhere in `s` (at its start with ^, to
// its end with $).
inline bool regex_match(std::string_view pattern, std::string_view s) {
  detail::Regex re;
  if (!detail::compile(pattern, &re)) return false;
  if (re.start) return detail::match_from(re, s, 0);
  for (size_t from = 0; from <= s.size(); ++from)
    if (detail::match_from(re, s, from)) return true;
  return false;
}

inline bool valid_regex(std::string_view pattern) {
  detail::Regex re;
  return detail::compile(pattern, &re);
}

inline bool filter_matches(const Filter& f, std::string_view path) {
  std::string_view a = f.arg;
  switch (f.kind) {
    case Kind::kLiteral: return path == a;
    case Kind::kPrefix: return path.substr(0, a.size()) == a;
    case Kind::kSubpath: {
      while (a.size() > 1 && a.back() == '/') a.remove_suffix(1);
      if (a == "/") return !path.empty() && path[0] == '/';
      return path == a || (path.size() > a.size() && path.substr(0, a.size()) == a && path[a.size()] == '/');
    }
    case Kind::kRegex: return regex_match(a, path);
  }
  return false;
}

// Whether a write to canonical guest path `path` is denied by `policy`.
inline bool write_denied(const Policy& policy, std::string_view path) {
  const Rule *filtered = nullptr, *unfiltered = nullptr, *fallback = nullptr;
  for (const Rule& r : policy.rules) {
    if (r.is_default) {
      fallback = &r;
    } else if (r.any.empty()) {
      unfiltered = &r;
    } else {
      for (const Filter& f : r.any)
        if (filter_matches(f, path)) {
          filtered = &r;
          break;
        }
    }
  }
  const Rule* decides = filtered ? filtered : unfiltered ? unfiltered : fallback;
  return decides && !decides->allow;
}

namespace detail {

// The profile read as nested lists: a node is a list, a symbol, a string or a regex.
struct Node {
  enum Type : uint8_t { kList, kSymbol, kString, kRegexLit } type = kList;
  std::string text;
  std::vector<Node> items;
};

struct Reader {
  std::string_view s;
  size_t i = 0;
  int depth = 0;

  void skip() {
    while (i < s.size()) {
      char c = s[i];
      if (c == ';') {
        while (i < s.size() && s[i] != '\n') ++i;
      } else if (c == ' ' || c == '\t' || c == '\n' || c == '\r') {
        ++i;
      } else {
        break;
      }
    }
  }

  bool quoted(std::string* out) {  // at the opening quote
    ++i;
    while (i < s.size() && s[i] != '"') {
      if (s[i] == '\\' && i + 1 < s.size()) {
        char e = s[i + 1];
        if (e == '"' || e == '\\') {
          *out += e;
          i += 2;
          continue;
        }
      }
      *out += s[i++];
    }
    if (i >= s.size()) return false;
    ++i;
    return true;
  }

  bool node(Node* out) {
    skip();
    if (i >= s.size()) return false;
    char c = s[i];
    if (c == '(') {
      if (++depth > 64) return false;
      ++i;
      out->type = Node::kList;
      for (;;) {
        skip();
        if (i >= s.size()) return false;
        if (s[i] == ')') {
          ++i;
          --depth;
          return true;
        }
        Node child;
        if (!node(&child)) return false;
        out->items.push_back(std::move(child));
      }
    }
    if (c == ')') return false;
    if (c == '"') {
      out->type = Node::kString;
      return quoted(&out->text);
    }
    if (c == '#' && i + 1 < s.size() && s[i + 1] == '"') {
      ++i;
      out->type = Node::kRegexLit;
      return quoted(&out->text);
    }
    out->type = Node::kSymbol;
    while (i < s.size() && s[i] != '(' && s[i] != ')' && s[i] != ' ' && s[i] != '\t' && s[i] != '\n' &&
           s[i] != '\r' && s[i] != ';' && s[i] != '"')
      out->text += s[i++];
    return !out->text.empty();
  }
};

inline bool is_list(const Node& n, std::string_view head) {
  return n.type == Node::kList && !n.items.empty() && n.items[0].type == Node::kSymbol && n.items[0].text == head;
}

// A filter's argument: a string, (param "NAME") or (string-append ARG...).
inline bool value(const Node& n, const Params& params, std::string* out) {
  if (n.type == Node::kString) {
    *out += n.text;
    return true;
  }
  if (is_list(n, "param") && n.items.size() == 2 && n.items[1].type == Node::kString) {
    for (const auto& [k, v] : params)
      if (k == n.items[1].text) {
        *out += v;
        return true;
      }
    return false;
  }
  if (is_list(n, "string-append")) {
    for (size_t k = 1; k < n.items.size(); ++k)
      if (!value(n.items[k], params, out)) return false;
    return true;
  }
  return false;
}

inline bool filter(const Node& n, const Params& params, std::vector<Filter>* out) {
  if (n.type != Node::kList || n.items.empty() || n.items[0].type != Node::kSymbol) return false;
  const std::string& head = n.items[0].text;
  if (head == "require-any") {
    for (size_t k = 1; k < n.items.size(); ++k)
      if (!filter(n.items[k], params, out)) return false;
    return n.items.size() > 1;
  }
  if (head == "require-all" && n.items.size() == 2) return filter(n.items[1], params, out);
  if (n.items.size() != 2) return false;
  Filter f;
  if (head == "literal" || head == "path-literal") f.kind = Kind::kLiteral;
  else if (head == "subpath") f.kind = Kind::kSubpath;
  else if (head == "prefix" || head == "path-prefix") f.kind = Kind::kPrefix;
  else if (head == "regex" || head == "path-regex") f.kind = Kind::kRegex;
  else return false;
  const Node& arg = n.items[1];
  if (f.kind == Kind::kRegex) {
    if (arg.type != Node::kRegexLit && arg.type != Node::kString) return false;
    f.arg = arg.text;
    if (!valid_regex(f.arg)) return false;
  } else if (!value(arg, params, &f.arg)) {
    return false;
  }
  out->push_back(std::move(f));
  return true;
}

// file-write* itself, or all file operations; some writes only (file-write-data, -mode, ...).
inline bool writes(std::string_view op) { return op == "file*" || op == "file-write*"; }
inline bool some_writes(std::string_view op) { return op.substr(0, 11) == "file-write-"; }

}  // namespace detail

// Reads `text`'s file-write rules into `out`. False (with why) for text that is not a profile.
inline bool parse(std::string_view text, const Params& params, Policy* out, std::string* why) {
  detail::Reader r{text};
  for (;;) {
    r.skip();
    if (r.i >= text.size()) return true;
    detail::Node form;
    if (!r.node(&form)) {
      if (why) *why = "unbalanced or unreadable at offset " + std::to_string(r.i);
      return false;
    }
    if (form.type != detail::Node::kList || form.items.empty() || form.items[0].type != detail::Node::kSymbol) continue;
    const std::string& verb = form.items[0].text;
    if (verb != "allow" && verb != "deny") continue;  // version, debug, import, define, ...
    bool write = false, deflt = false, some = false;
    std::vector<const detail::Node*> filters;
    for (size_t k = 1; k < form.items.size(); ++k) {
      const detail::Node& item = form.items[k];
      if (item.type == detail::Node::kSymbol) {
        if (detail::writes(item.text)) write = true;
        else if (detail::some_writes(item.text)) some = true;
        else if (item.text == "default") deflt = true;
      } else if (item.type == detail::Node::kList && !detail::is_list(item, "with")) {
        filters.push_back(&item);
      }
    }
    if (!write && some) {  // only some writes: not told apart here
      ++out->unsupported;
      continue;
    }
    if (!write && !deflt) continue;
    Rule rule;
    rule.allow = verb == "allow";
    rule.is_default = !write;
    bool ok = true;
    for (const detail::Node* f : filters) ok = ok && detail::filter(*f, params, &rule.any);
    if (!ok || (rule.is_default && !filters.empty())) {
      ++out->unsupported;
      continue;
    }
    out->rules.push_back(std::move(rule));
  }
}

}  // namespace idroid::sbpl
