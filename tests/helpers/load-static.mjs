import { register } from 'node:module';
import { pathToFileURL, fileURLToPath } from 'node:url';

register('./stub-loader.mjs', import.meta.url);
const STATIC = fileURLToPath(new URL('../../static/', import.meta.url));
let counter = 0;

// Lädt static/<name> frisch (eigene Modulinstanz je Aufruf); Abhängigkeiten laufen über stub-loader.mjs.
export function importStatic(name) {
  return import(`${pathToFileURL(STATIC + name).href}?n=${counter++}`);
}
