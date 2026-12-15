import type { CommentToken, Diagnostic, SourcePos, SourceRange, Token } from "./types.ts";

export interface LexResult {
  tokens: Token[];
  comments: CommentToken[];
  diagnostics: Diagnostic[];
}

export function tokenizeBistro(text: string, file = "<memory>"): LexResult {
  const tokens: Token[] = [];
  const comments: CommentToken[] = [];
  const diagnostics: Diagnostic[] = [];

  let i = 0;
  let line = 1;
  let col = 1;
  const n = text.length;

  const pos = (): SourcePos => ({ line, col, offset: i });
  const makeRange = (start: SourcePos, end: SourcePos): SourceRange => ({ file, start, end });

  while (i < n) {
    const ch = text[i];
    if (ch === " " || ch === "\t" || ch === "\r") {
      i++;
      col++;
    } else if (ch === "\n") {
      i++;
      line++;
      col = 1;
    } else if (ch === "/" && text[i + 1] === "/") {
      const start = pos();
      i += 2;
      col += 2;
      const bodyStart = i;
      while (i < n && text[i] !== "\n") {
        i++;
        col++;
      }
      comments.push({
        kind: "line",
        text: text.slice(bodyStart, i).trim(),
        range: makeRange(start, pos()),
      });
    } else if (ch === "/" && text[i + 1] === "*") {
      const start = pos();
      i += 2;
      col += 2;
      const bodyStart = i;
      while (i + 1 < n && !(text[i] === "*" && text[i + 1] === "/")) {
        if (text[i] === "\n") {
          line++;
          col = 1;
        } else {
          col++;
        }
        i++;
      }
      if (i + 1 >= n) {
        if (i < n) {
          i++;
          col++;
        }
        diagnostics.push({
          severity: "error",
          message: "Unterminated block comment",
          range: makeRange(start, pos()),
          code: "lex.unterminated-comment",
        });
        break;
      }
      const bodyEnd = i;
      i += 2;
      col += 2;
      comments.push({
        kind: "block",
        text: text
          .slice(bodyStart, bodyEnd)
          .split("\n")
          .map((l) => l.replace(/^\s*\*\s?/, "").trimEnd())
          .join("\n")
          .trim(),
        range: makeRange(start, pos()),
      });
    } else if (ch === "." && text[i + 1] === ".") {
      const start = pos();
      i += 2;
      col += 2;
      tokens.push({ kind: "DOTDOT", value: "..", range: makeRange(start, pos()) });
    } else if (";.:={}[]-<>(), ".includes(ch) && ch !== " ") {
      const start = pos();
      i++;
      col++;
      tokens.push({ kind: ch, value: ch, range: makeRange(start, pos()) });
    } else if (ch === '"') {
      const start = pos();
      i++;
      col++;
      let buf = "";
      let terminated = false;
      const escMap: Record<string, string> = { '"': '"', "\\": "\\", n: "\n", r: "\r", t: "\t" };
      while (i < n) {
        if (text[i] === '"') {
          i++;
          col++;
          terminated = true;
          break;
        }
        if (text[i] === "\n" || text[i] === "\r") {
          break;
        }
        if (text[i] === "\\") {
          const escStart = pos();
          if (i + 1 >= n || text[i + 1] === "\n" || text[i + 1] === "\r") {
            break;
          }
          const esc = text[i + 1];
          i += 2;
          col += 2;
          if (!(esc in escMap)) {
            diagnostics.push({
              severity: "error",
              message: `Invalid escape sequence '\\${esc}' in string literal`,
              range: makeRange(escStart, pos()),
              code: "lex.invalid-escape",
            });
            buf += esc;
          } else {
            buf += escMap[esc];
          }
          continue;
        }
        buf += text[i];
        i++;
        col++;
      }
      if (!terminated) {
        diagnostics.push({
          severity: "error",
          message: "Unterminated string literal",
          range: makeRange(start, pos()),
          code: "lex.unterminated-string",
        });
      }
      tokens.push({ kind: "STRING", value: buf, range: makeRange(start, pos()) });
    } else if (ch >= "0" && ch <= "9") {
      const start = pos();
      let j = i;
      let isFloat = false;
      if (ch === "0" && (text[i + 1] === "x" || text[i + 1] === "X" || text[i + 1] === "b" || text[i + 1] === "B")) {
        j += 2;
        while (j < n && /[A-Za-z0-9_]/.test(text[j])) j++;
      } else {
        while (j < n && /[0-9_]/.test(text[j])) j++;
        if (j + 1 < n && text[j] === "." && /[0-9]/.test(text[j + 1])) {
          isFloat = true;
          j++;
          while (j < n && /[0-9_]/.test(text[j])) j++;
        }
        if (j < n && (text[j] === "e" || text[j] === "E")) {
          let k = j + 1;
          if (k < n && (text[k] === "+" || text[k] === "-")) k++;
          if (k < n && /[0-9]/.test(text[k])) {
            isFloat = true;
            j = k;
            while (j < n && /[0-9_]/.test(text[j])) j++;
          }
        }
      }
      const raw = text.slice(i, j);
      col += j - i;
      i = j;
      tokens.push({ kind: isFloat ? "FLOAT" : "INT", value: raw, range: makeRange(start, pos()) });
    } else if (/[A-Za-z_]/.test(ch)) {
      const start = pos();
      let j = i + 1;
      while (j < n && /[A-Za-z0-9_]/.test(text[j])) j++;
      const raw = text.slice(i, j);
      col += j - i;
      i = j;
      tokens.push({ kind: "IDENT", value: raw, range: makeRange(start, pos()) });
    } else {
      const start = pos();
      i++;
      col++;
      diagnostics.push({
        severity: "error",
        message: `Unexpected character '${ch}'`,
        range: makeRange(start, pos()),
        code: "lex.unexpected-char",
      });
    }
  }

  const eofPos = pos();
  tokens.push({ kind: "EOF", value: "", range: makeRange(eofPos, eofPos) });
  return { tokens, comments, diagnostics };
}
