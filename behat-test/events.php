<?php
// Loaded by the checked-out Behat version in discovery and execution. Keep
// the native formatter for diagnostics; never parse terminal output for counts.
namespace MoodleCI\Behat;

use Behat\Behat\EventDispatcher\Event\ExampleTested;
use Behat\Behat\EventDispatcher\Event\FeatureTested;
use Behat\Behat\EventDispatcher\Event\OutlineTested;
use Behat\Behat\EventDispatcher\Event\ScenarioTested;
use Behat\Behat\EventDispatcher\Event\StepTested;
use Behat\Testwork\EventDispatcher\Event\AfterExerciseCompleted;
use Behat\Testwork\EventDispatcher\Event\AfterSetup;
use Behat\Testwork\EventDispatcher\Event\AfterTested;
use Behat\Testwork\EventDispatcher\Event\ExerciseCompleted;
use Behat\Testwork\EventDispatcher\Event\SuiteTested;
use Behat\Testwork\Output\OutputManager;
use Behat\Testwork\Output\ServiceContainer\OutputExtension;
use Behat\Testwork\ServiceContainer\Extension;
use Behat\Testwork\ServiceContainer\ExtensionManager;
use Behat\Testwork\Tester\Result\ResultInterpreter;
use Behat\Testwork\Tester\Result\TestResult;
use Behat\Testwork\Tester\ServiceContainer\TesterExtension;
use Symfony\Component\Config\Definition\Builder\ArrayNodeDefinition;
use Symfony\Component\DependencyInjection\ContainerBuilder;
use Symfony\Component\DependencyInjection\Reference;
use Symfony\Component\EventDispatcher\EventSubscriberInterface;

final class WorkerEvents implements EventSubscriberInterface {
    private $outline;
    private $steps = 0;
    private $started;
    private $hookErrors = [];
    private $interpreter;
    private $output;

    public function __construct(ResultInterpreter $interpreter, ?OutputManager $output = null) {
        $this->interpreter = $interpreter;
        $this->output = $output;
    }

    public static function getSubscribedEvents(): array {
        $events = [
            ExerciseCompleted::BEFORE => ['redirectReports', 1000],
            OutlineTested::BEFORE => 'beginOutline', OutlineTested::AFTER => 'endOutline',
            ScenarioTested::BEFORE => 'beginScenario', ExampleTested::BEFORE => 'beginScenario',
            StepTested::AFTER => [['step']], ScenarioTested::AFTER => [['scenario']],
            ExampleTested::AFTER => [['scenario']], ExerciseCompleted::AFTER => ['finish', PHP_INT_MIN],
        ];
        $scopes = [SuiteTested::class, FeatureTested::class, ScenarioTested::class, ExampleTested::class, StepTested::class];
        foreach ($scopes as $scope) {
            $events[$scope::AFTER_SETUP] = 'checkHooks';
            $events[$scope::AFTER][] = ['checkHooks'];
        }
        return $events;
    }

    public function redirectReports(): void {
        if (!$this->output) {
            return;
        }
        // Behat has resolved the CLI and config paths. Leave console output alone.
        foreach ($this->output->getFormatters() as $name => $formatter) {
            $printer = $formatter->getOutputPrinter();
            if ($printer->getOutputPath() !== null) {
                $printer->setOutputPath(getenv('BEHAT_CI_RETRY_OUTPUT') . '/' . $name);
            }
        }
    }

    public function checkHooks($event, $name): void {
        // Scenario results don't include failures in their own teardown.
        if (($event instanceof AfterSetup && !$event->getSetup()->isSuccessful()) ||
                ($event instanceof AfterTested && !$event->getTeardown()->isSuccessful())) {
            $this->hookErrors[] = $name;
        }
    }

    private function write(array $event): void {
        $line = json_encode($event, JSON_THROW_ON_ERROR) . "\n";
        if (file_put_contents(getenv('BEHAT_CI_EVENTS'), $line, FILE_APPEND) !== strlen($line)) {
            throw new \RuntimeException('Cannot write Behat event');
        }
    }

    public function beginOutline($event): void {
        $this->outline = $event->getOutline()->getLine();
    }

    public function endOutline(): void {
        $this->outline = null;
    }

    public function beginScenario($event): void {
        if (!getenv('BEHAT_CI_DISCOVER')) {
            $this->started = hrtime(true);
            // Leave a breadcrumb in the worker artifact even if PHP dies mid-scenario.
            $this->write(['begin', basename($event->getFeature()->getFile()), $event->getScenario()->getLine()]);
        }
    }

    public function step($event): void {
        $this->steps++;
        if (!getenv('BEHAT_CI_DISCOVER')) {
            $this->write(['step', $event->getTestResult()->getResultCode()]);
        }
    }

    public function scenario($event): void {
        $line = $event->getScenario()->getLine();
        $selector = $event->getFeature()->getFile() . ':' . ($this->outline ?? $line);
        // Behat's example nodes include tags from the outline and examples table.
        $javascript = $event->getFeature()->hasTag('javascript') || $event->getScenario()->hasTag('javascript');
        $test = $event->getTestResult();
        $result = ['scenario', $event->getSuite()->getName(), $selector, $line, $this->steps,
            $test->getResultCode(), $javascript];
        if ($this->started !== null) {
            $result[] = round((hrtime(true) - $this->started) / 1e9, 3);
            // Strict mode can come from either the CLI or the active Behat profile.
            if ($test->getResultCode() === TestResult::SKIPPED && $this->interpreter->interpretResult($test)) {
                $result[] = 'strict-skip';
            }
            $this->started = null;
        }
        $this->write($result);
        $this->steps = 0;
    }

    public function finish($event): void {
        // Stop-on-failure also dispatches ExerciseCompleted::AFTER, with an abort event.
        if ($this->hookErrors) {
            $this->write(['hook-error', $this->hookErrors]);
        } else {
            $this->write([$event instanceof AfterExerciseCompleted ? 'end' : 'aborted']);
        }
    }
}

return new class implements Extension {
    public function getConfigKey(): string { return 'moodle_ci_events'; }
    public function initialize(ExtensionManager $extensionManager): void {}
    public function configure(ArrayNodeDefinition $builder): void {}
    public function load(ContainerBuilder $container, array $config): void {
        $subscriber = $container->register('moodle_ci.events', WorkerEvents::class)->addTag('event_dispatcher.subscriber');
        $subscriber->addArgument(new Reference(TesterExtension::RESULT_INTERPRETER_ID));
        if (getenv('BEHAT_CI_RETRY_OUTPUT')) {
            $subscriber->addArgument(new Reference(OutputExtension::MANAGER_ID));
        }
    }
    public function process(ContainerBuilder $container): void {}
};
