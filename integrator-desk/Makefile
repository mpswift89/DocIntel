# Integrator Desk. `make install` builds the app and puts it in /Applications.
.PHONY: help content verify project test build install run icon clean
APP := Integrator Desk.app
DERIVED := .build/app

help:        ## show this list
	@grep -E '^[a-z]+: .*##' $(MAKEFILE_LIST) | sed 's/:[^#]*##/ —/'
content:     ## put the cases and guides into the app's content file
	python3 tools/desk.py build
verify:      ## prove every case against the real projects (about 15 minutes): test fails, change, test passes, full suite
	python3 tools/desk.py verify --jobs 6
	python3 tools/desk.py build --strict
project: content ## create the Xcode project
	xcodegen generate --quiet
test: content ## unit tests: search, data, Markdown, code comparison, links of the guides
	cd DeskKit && swift test
build: project ## Release build
	xcodebuild -quiet -project IntegratorDesk.xcodeproj -scheme IntegratorDesk -configuration Release \
	  -destination 'generic/platform=macOS' -derivedDataPath $(DERIVED) CODE_SIGN_IDENTITY=- build
install: build ## copy to /Applications (quit the app first)
	@! pgrep -xq "Integrator Desk" || { echo "Quit Integrator Desk first."; exit 1; }
	rm -rf "/Applications/$(APP)"
	ditto "$(DERIVED)/Build/Products/Release/$(APP)" "/Applications/$(APP)"
	@echo "Installed: /Applications/$(APP)"
run: install ## install and open
	open "/Applications/$(APP)"
icon:        ## draw the app icon again
	swift scripts/make_icon.swift App/Assets.xcassets/AppIcon.appiconset
clean:       ## delete build results
	rm -rf .build DeskKit/.build IntegratorDesk.xcodeproj
