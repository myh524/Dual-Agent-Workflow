import time

from datetime import datetime

from process_manager import ProcessManager


manager = ProcessManager()

project = "process_test_" + datetime.now().strftime(
    "%Y%m%d_%H%M%S"
)

print("INITIAL STATUS:")
print(manager.status(project))

print("\nSTART PROCESS:")

result = manager.start(
    project=project,
    mode="mock",
    max_rounds=5
)

print(result)

print("\nMONITOR PROCESS:")

while True:

    status = manager.status(project)

    print(status)

    if not status["managed_running"]:
        break

    time.sleep(1)

print("\nFINAL STATUS:")
print(manager.status(project))

print("\nORCHESTRATOR LOG:")
print(result["log"])

with open(
    result["log"],
    encoding="utf-8",
    errors="replace"
) as file:

    print(file.read())