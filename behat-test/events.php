<?php
// Loaded by the checked-out Behat version in discovery and execution. Keep
// the native formatter for diagnostics; never parse terminal output for counts.
namespace MoodleCI\Behat;

use Behat\Behat\EventDispatcher\Event\ExampleTested;
use Behat\Behat\EventDispatcher\Event\OutlineTested;
use Behat\Behat\EventDispatcher\Event\ScenarioTested;
use Behat\Behat\EventDispatcher\Event\StepTested;
use Behat\Testwork\EventDispatcher\Event\ExerciseCompleted;
use Behat\Testwork\ServiceContainer\Extension;
use Behat\Testwork\ServiceContainer\ExtensionManager;
use Symfony\Component\Config\Definition\Builder\ArrayNodeDefinition;
use Symfony\Component\DependencyInjection\ContainerBuilder;
use Symfony\Component\EventDispatcher\EventSubscriberInterface;

final class WorkerEvents implements EventSubscriberInterface {
    private $outline;
    private $steps = 0;
    private $started;

    public static function getSubscribedEvents(): array {
        return [
            OutlineTested::BEFORE => 'beginOutline', OutlineTested::AFTER => 'endOutline',
            ScenarioTested::BEFORE => 'beginScenario', ExampleTested::BEFORE => 'beginScenario',
            StepTested::AFTER => 'step', ScenarioTested::AFTER => 'scenario',
            ExampleTested::AFTER => 'scenario', ExerciseCompleted::AFTER => 'finish',
        ];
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
        $result = ['scenario', $event->getSuite()->getName(), $selector, $line, $this->steps,
            $event->getTestResult()->getResultCode(), $javascript];
        if ($this->started !== null) {
            $result[] = round((hrtime(true) - $this->started) / 1e9, 3);
            $this->started = null;
        }
        $this->write($result);
        $this->steps = 0;
    }

    public function finish(): void {
        $this->write(['end']);
    }
}

return new class implements Extension {
    public function getConfigKey(): string { return 'moodle_ci_events'; }
    public function initialize(ExtensionManager $extensionManager): void {}
    public function configure(ArrayNodeDefinition $builder): void {}
    public function load(ContainerBuilder $container, array $config): void {
        $container->register('moodle_ci.events', WorkerEvents::class)->addTag('event_dispatcher.subscriber');
    }
    public function process(ContainerBuilder $container): void {}
};
