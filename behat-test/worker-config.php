<?php
// Included only for a parallel CI job. Each CLI and its web server inherit the
// same worker number. Worker zero is the install from which the others clone.
$worker = (int)getenv('BEHAT_CI_WORKER');
$key = sprintf('ci_behat_%04d', $worker);
$workspace = dirname($CFG->dataroot);
$socketdir = getenv('BEHAT_OBSERVATIONS') . '/socket';
$CFG->dbhost = 'localhost';
$CFG->dboptions['dbsocket'] = $CFG->dbtype === 'mysqli' ? "$socketdir/mysqld.sock" : $socketdir;
$CFG->localcachedir = "$workspace/moodledata/$key-localcache";
$CFG->behat_dbname = $key;
$CFG->behat_dataroot = "$workspace/$key";
$CFG->behat_wwwroot = 'http://127.0.0.1:' . (8000 + $worker);
$CFG->behat_faildump_path = "$workspace/behat-reports/$key/faildump";
$CFG->behat_profiles['default']['capabilities']['extra_capabilities']['chromeOptions']['args'][] = '--headless';
