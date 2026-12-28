"""Run the adoption browser journey on a disposable, two-service local Compose project."""

from adopt_compose_smoke import fixture
from adoption_browser import exercise


def main():
    with fixture() as f:

        def verify(version):
            assert f.sibling() == f.initial
            f.verify(version)

        exercise(
            f.root.parent,
            f.spec,
            f.root,
            image=f.new,
            next_version="3.13",
            verify=verify,
        )
        verify("3.12")
        assert not f.override.exists()
        print("PASS Compose browser, original declaration restored, worker unchanged")


if __name__ == "__main__":
    main()
