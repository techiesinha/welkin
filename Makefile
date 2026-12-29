.PHONY: deb release

deb:
	sudo apt-get install -y --no-install-recommends debhelper
	chmod +x debian/rules debian/postinst
	dpkg-buildpackage -us -uc -b
	@echo ""
	@echo "Built: ../welkin_$$(dpkg-parsechangelog -Sversion)_all.deb"

release:
	@[ -n "$(VERSION)" ] || { echo "Usage: make release VERSION=1.1.0 MSG='what changed'"; exit 1; }
	@[ -n "$(MSG)" ]     || { echo "Usage: make release VERSION=1.1.0 MSG='what changed'"; exit 1; }
	sudo apt-get install -y --no-install-recommends devscripts gh
	# 1. Bump app_version in common/config.json
	python3 -c "\
import json; \
p='common/config.json'; \
c=json.load(open(p)); \
c['app_version']='$(VERSION)'; \
open(p,'w').write(json.dumps(c,indent=4)+'\n')"
	# 2. Prepend entry to debian/changelog
	DEBEMAIL="abhisheksinha.cdac@gmail.com" DEBFULLNAME="Abhishek Sinha" \
	  dch --newversion $(VERSION) --distribution stable --no-auto-nmu "$(MSG)"
	# 3. Commit, tag, push
	git add common/config.json debian/changelog
	git commit -m "Release v$(VERSION)"
	git tag v$(VERSION)
	git push
	git push --tags
	# 4. Build the .deb
	$(MAKE) deb
	# 5. Publish GitHub release and upload .deb
	gh release create v$(VERSION) ../welkin_$(VERSION)_all.deb \
		--title "Welkin v$(VERSION)" \
		--notes "$(MSG)"
