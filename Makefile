.PHONY: deb publish release

deb:
	sudo apt-get install -y --no-install-recommends debhelper
	chmod +x debian/rules debian/postinst
	dpkg-buildpackage -us -uc -b

publish:
	@[ -n "$(VERSION)" ] || { echo "Usage: make publish VERSION=1.0.0 MSG='what changed'"; exit 1; }
	@[ -n "$(MSG)" ]     || { echo "Usage: make publish VERSION=1.0.0 MSG='what changed'"; exit 1; }
	sudo apt-get install -y --no-install-recommends debhelper gh
	$(MAKE) deb
	gh release create v$(VERSION) ../welkin_$(VERSION)_all.deb \
		--title "Welkin v$(VERSION)" \
		--notes "$(MSG)"

release:
	@[ -n "$(VERSION)" ] || { echo "Usage: make release VERSION=1.1.0 MSG='what changed'"; exit 1; }
	@[ -n "$(MSG)" ]     || { echo "Usage: make release VERSION=1.1.0 MSG='what changed'"; exit 1; }
	sudo apt-get install -y --no-install-recommends debhelper devscripts gh
	python3 -c "\
import json; \
p='common/config.json'; \
c=json.load(open(p)); \
c['app_version']='$(VERSION)'; \
open(p,'w').write(json.dumps(c,indent=4)+'\n')"
	DEBEMAIL="sinha@live.in" DEBFULLNAME="Abhishek Sinha" \
	  dch --newversion $(VERSION) --distribution stable --no-auto-nmu "$(MSG)"
	git add common/config.json debian/changelog
	git commit -m "Release v$(VERSION)"
	git tag v$(VERSION)
	git push
	git push --tags
	$(MAKE) publish VERSION=$(VERSION) MSG="$(MSG)"
