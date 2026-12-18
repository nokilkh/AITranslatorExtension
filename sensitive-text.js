// Test a complete paragraph before splitting or batching. Keep expressions
// bounded around delimiters so long articles do not cause quadratic scans.
(() => {
  'use strict';
  const patterns = [
    /[^\s@<>]@[a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63})*\.[a-z]{2,63}\b/i,
    /-----\s*(?:BEGIN|END) (?:[A-Z0-9]+ ){0,4}PRIVATE KEY\s*-----/i,
    /\b(?:sk-[\w-]{16,}|xai-[\w-]{24,}|gh[pousr]_\w{20,}|github_pat_\w{20,}|AIza[\w-]{30,}|(?:AKIA|ASIA)[A-Z0-9]{16}|xox[baprs]-[\w-]{16,})/,
    /\b(?:bearer|authorization:\s*basic)\s+[a-z0-9._~+/=-]{12,}/i,
    /\beyJ[\w-]{6,}\.eyJ[\w-]{6,}\.[\w-]{8,}/,
    /\b[a-z][\w+.-]{0,24}:\/\/[^\s/:@]+:[^\s/@]+@/i,
    /\b(?:set-cookie|cookie)["']?\s*:\s*["']?[\w.-]+=[^;\s"']{6,}/i,
    /(?:\b(?:[\w-]{1,48}[_-])?(?:api[ _-]?key|(?:access|refresh|auth|session|id)[ _-]?token|token|(?:client[ _-]?)?secret|access[ _-]?key|password|passwd|pwd|authorization|cookie)|密碼|密码|密鑰|密钥)["']?\s*[:=：]\s*["']?[^\s"'<>;,]{6,}/i
  ];
  globalThis.hasSensitiveText = text => typeof text === 'string' && patterns.some(pattern => pattern.test(text));
})();
