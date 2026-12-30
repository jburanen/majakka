# Namecheap DNS

Shows, adds, changes and removes the public DNS records of the domains in a Namecheap account, over the
[Namecheap API](https://www.namecheap.com/support/api/methods/). This plugin uses no hosts.

## Setting it up

The page of the plugin has a setup (**Namecheap DNS › Set up**) that walks you through it:

1. **Start in the sandbox.** Namecheap asks you to try the API in its sandbox first: a free test copy of Namecheap,
   with an account of its own, at `www.sandbox.namecheap.com`. Sandbox API access has no requirements. For
   production, your account must meet Namecheap's requirements, or ask their support.
2. **Turn API access on.** Profile > Tools > Business & Dev Tools > Namecheap API Access > MANAGE. Turn it on, accept
   the terms, enter your password, and copy the API key. Your Namecheap username is the API username.
3. **Enter the credentials** with **Edit** in the panel Credentials: username, API key, environment (sandbox or production), and
   the public IPv4 address that Majakka's calls come from. The key is stored encrypted, where only this plugin can
   read it. The same fields are in the plugin's settings.
4. **Whitelist that address** at Namecheap: Edit next to Whitelisted IPs, then Add IP. Namecheap only takes IPv4.
5. **Test.** Majakka reads your list of domains. If Namecheap refuses the address, Majakka shows the address that
   Namecheap saw, to use that one instead.
6. Later, repeat steps 2 to 5 with your real account and the environment Production.

If you reset the API key at Namecheap, Majakka stops working until you enter the new one.

## The pages

What you add or change is in a drawer on the right. **Add Record**, on the page of a domain, adds a record of any type: A,
AAAA, ALIAS, CAA, CNAME, MX, MXE, NS, TXT, and the redirects URL (302), URL301 and FRAME (masked).

| Panel | What it does |
|---|---|
| Domains | The domains of the account, whether they use Namecheap's DNS, and when they expire. Under Records, how many A, CNAME, TXT, MX and CAA records each has, and how many of other types, once its records were read. Next to each name, when its records were last read; the button at the end of the row reads them again. Click one for its records, or its star to keep it at the top, for you |
| Domain expiration | A ring of all domains. Those not set to auto-renew are red if they expire within 30 days (or have expired), orange in 31 to 90 days, and yellow later. Those set to auto-renew are green. Click a part to show only those domains in Domains, and again to show all |
| Namecheap account | Which account and environment are used, and whether the last test worked |
| Records (page of a domain) | The records, to change with the pencil or remove with the bin. Select rows to remove several. The buttons above it show only some types |
| Mail (page of a domain) | How the domain receives mail, see below |

Domains that use other DNS servers are listed, but their records cannot be changed here. Neither can those of domains
that have expired, or that the account may not change.

## How changes are made safely

Namecheap's `setHosts` replaces **all** records of a domain: the ones that are not in the call are deleted. So for
every change, Majakka:

1. reads all records of the domain again, at that moment;
2. writes nothing if they changed since you loaded the page, if the domain does not use Namecheap's DNS, or if
   anything in Namecheap's answer is a type or part that Majakka does not know;
3. makes the change in that list, and checks that every other record is still there, unchanged;
4. writes the whole list;
5. reads it back, and fails the job if it is not what was written.

Changes are jobs, so the activity log has them (`namecheap.add`, `namecheap.edit`, `namecheap.remove`,
`namecheap.remove_many`). The output of each job has all records before and after, to undo a change by hand.

**Mail.** With every change, Namecheap also needs to know how the domain receives mail (`EmailType`): custom MX
records, email forwarding, or Private Email. A wrong one could stop your mail. Majakka uses what Namecheap says, or the
MX or MXE records of the domain. If it cannot tell, it changes nothing until you choose, in the panel Mail, what
Namecheap shows under Mail Settings. Adding the first MX record switches mail to the MX records, so it asks first.

## Workflows

**Add a public DNS record** and **Remove a public DNS record** can be steps of workflows, such as for an ACME TXT
record. The field for the domain suggests those of the account.

Three more only read, for conditions and checks:

| Action | Output |
|---|---|
| `namecheap.read_records` | The records of a domain, one on each line: `www A 192.0.2.10`. `@` is the domain itself |
| `namecheap.check_record` | `present` or `missing`. Without a value, any record of that type will do |
| `namecheap.compare_records` | `same`, or what differs from a list like that of `read_records`. |

The last two can also be conditions of **If**: choose them with **Add condition**, such as "A public DNS record is there". As a step of
their own, they fail if the record is missing or something differs, unless you turn that off. If the records cannot be read, or the
domain uses the DNS of another provider, the step or the If always fails. To compare a domain with a zone of Windows DNS, read
both, and compare the two outputs in a condition.

## Limits

The documentation gives no rate limits, so Majakka makes at most 20 calls a minute. It reads the list of domains
every 10 minutes at most, and the records of a domain only while its page is open, at most once a minute. After a
refused sign-in it reads nothing by itself until the credentials change. After "too many login attempts" it makes no
calls for 30 minutes.
