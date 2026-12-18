// stub
export const FEEDBACK_MAX = 2000;
export function clipFeedback(text) { return text; }
export function joinDictation(basis, live) { return live; }
export function createFeedbackSaver() { return { set() {}, flush: async () => true, flushNow() {}, dispose() {} }; }
