// Node-Loader-Hooks: '/x.js' -> static/x.js (Query wird abgeschnitten, damit jede Importzeile
// über ?n=<Zähler> frische Instanzen bekommt). Module aus STUBBED werden durch Stubs ersetzt,
// deren Verhalten der Test in globalThis.__stubs[<Name>] liefert; Exportnamen stammen aus der Importzeile des Importeurs.
import { readFileSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';

const STATIC = fileURLToPath(new URL('../../static/', import.meta.url));
const REAL = new Set(['speech.js', 'ndjson-stream.js', 'question-log-blocks.js', 'autosize-input.js', 'answer-review-rank.js', 'answer-review-feedback.js', 'source-lang.js', 'source-translation.js', 'answer-render.js']);

export async function resolve(specifier, context, next) {
  if (specifier.startsWith('/') && !specifier.startsWith('//')) {
    const [path, query = ''] = specifier.split('?');
    const name = path.slice(1);
    if (REAL.has(name)) return { url: pathToFileURL(STATIC + name).href, shortCircuit: true };
    const parent = fileURLToPath(context.parentURL.split('?')[0]);
    const src = readFileSync(parent, 'utf8');
    const m = src.match(new RegExp(`import\\s*\\{([^}]*)\\}\\s*from\\s*'${specifier.replace(/[.?]/g, '\\$&')}'`));
    const names = m ? m[1].replace(/\/\/.*$/gm, '').split(',').map((s) => s.trim()).filter(Boolean) : [];
    const n = new URL(context.parentURL).searchParams.get("n") ?? "0";
    return { url: `stub:///${name}?names=${names.join(",")}&n=${n}`, shortCircuit: true };
  }
  return next(specifier, context);
}

export async function load(url, context, next) {
  if (url.startsWith('stub:')) {
    const u = new URL(url);
    const names = (u.searchParams.get('names') || '').split(',').filter(Boolean);
    const body = names.map((n) => `export const ${n} = (globalThis.__stubs?.[${JSON.stringify(u.pathname.slice(1))}]?.${n}) ?? (() => undefined);`).join('\n');
    return { format: 'module', source: body || 'export {};', shortCircuit: true };
  }
  return next(url, context);
}
