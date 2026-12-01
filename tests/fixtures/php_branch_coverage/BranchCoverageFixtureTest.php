<?php

use PHPUnit\Framework\TestCase;

require_once __DIR__ . '/src/choose_value.php';

final class BranchCoverageFixtureTest extends TestCase
{
    public function testFirstOutcome(): void
    {
        self::assertSame('first', choose_value(true));
    }

    public function testSecondOutcome(): void
    {
        self::assertSame('second', choose_value(false));
    }
}
