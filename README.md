# Mandrake Cooker mailing list archive

The public development mailing list for Mandrake Linux, later Mandriva. The Gmane group `gmane.linux.mandrake.cooker.devel` followed the list across changes of address, including the later list hosted by Zarb.

This repository currently contains the archive software. The mailbox and public search index are being prepared. Once released, the mailbox will include the headers, MIME parts and attachments received from the public mailing-list sources. The static archive supports stable message links, parent and reply navigation, month indexes and full-text search.

## Sources and scope

* [Gmane](https://gmane.io/) serves the public group over NNTP. The 3 December 2026 inventory names 253,609 available articles with article numbers between 1 and 317,580. Unlisted numbers do not establish how many messages originally passed through the mailing list.
* The [2014 Giganews capture](https://archive.org/details/usenet-gmane.linux) and [2020 Usenet capture](https://archive.org/details/FULL-USENET-BACKUP-2020-Oct-gmane.linux.mandrake.cooker.devel.587.mbox.7z) provide supplementary records. Coverage counts distinguish source records, duplicate identifiers, public messages, and records withheld by archive headers.
* The public export honors explicit archive opt-outs and deduplicates preserved message identifiers. The earlier [Mail Archive collection](https://www.mail-archive.com/cooker@linux-mandrake.com/) and [MARC collection](https://marc.info/?l=mandrake-cooker) provide useful independent sources, including material predating the earliest article number in Gmane.
* Authors retain their rights in their posts. A display page renders the readable message text. The downloadable mailbox contains the original MIME representation.

## Reproduce the searchable site

Use Python 3.13 or newer. Place the release mailbox and coverage report in the current directory and run:

```sh
python3 build_site.py mandrake-cooker-public.mbox.gz coverage.json site
python3 -m http.server --directory site 8000
```

The builder checks the mailbox checksum before rendering, and writes the message pages, month indexes, search index and XML sitemaps to the output directory.
