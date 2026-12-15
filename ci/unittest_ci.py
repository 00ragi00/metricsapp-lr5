import argparse
import os
import time
import unittest


def escape(value):
    return (str(value).replace("|", "||").replace("'", "|'")
            .replace("\n", "|n").replace("\r", "|r").replace("[", "|[").replace("]", "|]"))


def service_message(event, **attributes):
    if os.environ.get("TEAMCITY_VERSION"):
        fields = " ".join(f"{key}='{escape(value)}'" for key, value in attributes.items())
        print(f"##teamcity[{event} {fields}]", flush=True)


class TeamCityResult(unittest.TextTestResult):
    def startTest(self, test):
        super().startTest(test)
        self.started = time.monotonic()
        service_message("testStarted", name=test.id())

    def stopTest(self, test):
        elapsed_ms = int((time.monotonic() - self.started) * 1000)
        service_message("testFinished", name=test.id(), duration=elapsed_ms)
        super().stopTest(test)

    def addFailure(self, test, error):
        super().addFailure(test, error)
        self.report_failure(test, test, error)

    def addError(self, test, error):
        super().addError(test, error)
        if isinstance(test, unittest.TestCase):
            self.report_failure(test, test, error)

    def addSubTest(self, test, subtest, error):
        super().addSubTest(test, subtest, error)
        if error:
            self.report_failure(test, subtest, error)

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        service_message("testIgnored", name=test.id(), message=reason)

    def report_failure(self, test, case, error):
        service_message("testFailed", name=test.id(), message=str(error[1]),
                        details=self._exc_info_to_string(error, case))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory")
    parser.add_argument("--pattern", default="test_*.py")
    args = parser.parse_args()
    tests = unittest.defaultTestLoader.discover(args.directory, pattern=args.pattern)
    if not tests.countTestCases():
        parser.error("No tests discovered")
    result = unittest.TextTestRunner(verbosity=2, resultclass=TeamCityResult).run(tests)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
