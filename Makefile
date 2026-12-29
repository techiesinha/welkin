.PHONY: deb

# Local build only — for testing on a Linux machine.
# Releases are published automatically via GitHub Actions.
deb:
	sudo apt-get install -y --no-install-recommends debhelper
	chmod +x debian/rules debian/postinst
	dpkg-buildpackage -us -uc -b
	@echo ""
	@echo "Built: ../welkin_$$(dpkg-parsechangelog -Sversion)_all.deb"
