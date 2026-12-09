import { XMLParser } from 'fast-xml-parser';

export interface JUnitFailureCase {
  name: string;
  classname: string;
  message: string;
}

export interface JUnitSummary {
  tests: number;
  passed: number;
  failures: number;
  errors: number;
  skipped: number;
  durationSec: number;
  failedCases: JUnitFailureCase[];
}

function asArray<T>(val: T | T[] | undefined | null): T[] {
  if (val === undefined || val === null) return [];
  return Array.isArray(val) ? val : [val];
}

function toNum(val: unknown): number {
  const n = Number(val);
  return Number.isFinite(n) ? n : 0;
}

export function parseJUnitXml(xmlContent: string): JUnitSummary {
  const parser = new XMLParser({
    ignoreAttributes: false,
    attributeNamePrefix: '@_',
    textNodeName: '#text',
    parseTagValue: false,
  });

  const parsed = parser.parse(xmlContent) as Record<string, unknown>;
  const suitesRoot = parsed['testsuites'] as Record<string, unknown> | undefined;
  const rawSuites = suitesRoot
    ? asArray<Record<string, unknown>>(suitesRoot['testsuite'] as Record<string, unknown> | Record<string, unknown>[])
    : asArray<Record<string, unknown>>(parsed['testsuite'] as Record<string, unknown> | Record<string, unknown>[]);

  let tests = 0;
  let failures = 0;
  let errors = 0;
  let skipped = 0;
  let durationSec = 0;
  const failedCases: JUnitFailureCase[] = [];

  const collectSuite = (suite: Record<string, unknown>): void => {
    tests += toNum(suite['@_tests']);
    failures += toNum(suite['@_failures']);
    errors += toNum(suite['@_errors']);
    skipped += toNum(suite['@_skipped'] ?? suite['@_disabled']);
    durationSec += toNum(suite['@_time']);

    const cases = asArray<Record<string, unknown>>(
      suite['testcase'] as Record<string, unknown> | Record<string, unknown>[],
    );
    for (const tc of cases) {
      const failNode = tc['failure'] ?? tc['error'];
      if (failNode !== undefined) {
        const nodeObj =
          typeof failNode === 'object' && failNode !== null
            ? (failNode as Record<string, unknown>)
            : { '#text': String(failNode) };
        const message = String(
          nodeObj['@_message'] ?? nodeObj['#text'] ?? 'Test case failed',
        ).slice(0, 1000);
        failedCases.push({
          name: String(tc['@_name'] ?? 'unknown'),
          classname: String(tc['@_classname'] ?? ''),
          message,
        });
      }
    }

    // Handle nested testsuites (PHPUnit emits nested <testsuite> elements)
    const nested = asArray<Record<string, unknown>>(
      suite['testsuite'] as Record<string, unknown> | Record<string, unknown>[],
    );
    if (nested.length > 0 && toNum(suite['@_tests']) === 0) {
      for (const child of nested) {
        collectSuite(child);
      }
    }
  };

  for (const suite of rawSuites) {
    collectSuite(suite);
  }

  const passed = Math.max(0, tests - failures - errors - skipped);
  return {
    tests,
    passed,
    failures,
    errors,
    skipped,
    durationSec: Number(durationSec.toFixed(3)),
    failedCases,
  };
}
