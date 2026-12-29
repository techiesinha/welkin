.PHONY: deb

deb:
	sudo apt-get install -y --no-install-recommends debhelper
	chmod +x debian/rules debian/postinst
	dpkg-buildpackage -us -uc -b
	@echo ""
	@echo "Built: ../welkin_$$(dpkg-parsechangelog -Sversion)_all.deb"
