<?php

declare(strict_types=1);

use SebastianBergmann\CodeCoverage\CodeCoverage;

if ($argc !== 6) {
    fwrite(STDERR, "Usage: php export_php_branch_coverage.php <autoload> <source-root> <revision> <raw-report> <output>\n");
    exit(1);
}

[, $autoload, $sourceRoot, $revision, $rawReport, $output] = $argv;
$root = realpath($sourceRoot);
if ($root === false || !is_dir($root) || !preg_match('/^[a-f0-9]{40}$/D', $revision)) {
    throw new InvalidArgumentException('Expected a source directory and a full Git revision.');
}
$prefix = rtrim(str_replace('\\', '/', $root), '/') . '/';

require $autoload;
// PHPUnit --coverage-php creates executable PHP. Use only the report generated
// in the same trusted test run, never a downloaded or user-supplied artifact.
$coverage = require $rawReport;
if (!$coverage instanceof CodeCoverage || !$coverage->collectsBranchAndPathCoverage()) {
    throw new RuntimeException('Expected a PHPUnit report collected with Xdebug path coverage.');
}

$data = $coverage->getData();
$functionsByFile = $data->functionCoverage();
$files = [];
$lineTotal = $lineCovered = $branchTotal = $branchCovered = $filesWithBranchData = 0;

foreach ($data->lineCoverage() as $absolutePath => $lineHits) {
    $path = str_replace('\\', '/', $absolutePath);
    if (!str_starts_with($path, $prefix)) {
        throw new RuntimeException("Coverage source is outside the given root: $path");
    }
    $path = substr($path, strlen($prefix));

    $lines = ['covered' => 0, 'total' => 0, 'missing' => []];
    ksort($lineHits, SORT_NUMERIC);
    foreach ($lineHits as $line => $hits) {
        if ($hits === null) {
            continue;
        }
        ++$lines['total'];
        if ($hits) {
            ++$lines['covered'];
        } else {
            $lines['missing'][] = $line;
        }
    }
    $lineTotal += $lines['total'];
    $lineCovered += $lines['covered'];

    $branches = null;
    // PHPUnit can synthesize missing lines for unloaded files without knowing
    // their branch denominator. Keep those files visibly unmeasured.
    if (array_key_exists($absolutePath, $functionsByFile)) {
        $branches = ['covered' => 0, 'total' => 0, 'missing' => []];
        $functions = $functionsByFile[$absolutePath];
        ksort($functions);
        foreach ($functions as $function => $functionData) {
            foreach ($functionData['branches'] as $id => $branch) {
                ++$branches['total'];
                if ($branch['hit']) {
                    ++$branches['covered'];
                } else {
                    $branches['missing'][] = [
                        'function' => $function,
                        'id' => $id,
                        'start_line' => $branch['line_start'],
                        'end_line' => $branch['line_end'],
                    ];
                }
            }
        }
        ++$filesWithBranchData;
        $branchTotal += $branches['total'];
        $branchCovered += $branches['covered'];
    }

    $files[$path] = ['lines' => $lines, 'branches' => $branches];
}

if ($lineTotal === 0 || $branchTotal === 0) {
    throw new RuntimeException('The pilot requires nonempty line and branch measurements.');
}

ksort($files);
$report = [
    'schema_version' => 1,
    'revision' => $revision,
    'format' => 'php-xdebug-json',
    'totals' => [
        'lines' => ['covered' => $lineCovered, 'total' => $lineTotal],
        'branches' => ['covered' => $branchCovered, 'total' => $branchTotal],
        'files_with_branch_data' => $filesWithBranchData,
        'files' => count($files),
    ],
    'files' => $files,
];

if (file_put_contents($output, json_encode($report, JSON_THROW_ON_ERROR | JSON_PRETTY_PRINT) . "\n") === false) {
    throw new RuntimeException("Unable to write report: $output");
}
