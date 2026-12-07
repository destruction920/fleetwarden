# Email

The portal sends invitations, password reset links and alert notifications through a mail account of yours.
Without email, everything still works: the portal shows each link so you can pass it on yourself.

## Setting it up in the portal

1. Open **Email** (under Administration).
2. Pick your provider: **Gmail or Google Workspace**, **Microsoft 365 / Outlook** or **Other mail server**.
3. Enter the email address and its password.
4. Choose **Save and send me a test**, then check that the test arrived. Look in the spam folder too.

The password is stored encrypted and is never shown again. The Email page shows whether the last email went out.

### Gmail and Google Workspace

Google refuses your normal password. Turn on 2-Step Verification, create an **app password** (Google account >
Security > App passwords), and enter its 16 letters as the password.

### Microsoft 365

Use the mailbox password, or an app password if the account uses two-step sign-in. Your Microsoft 365 administrator
may need to allow **Authenticated SMTP** for the mailbox.

### Other mail servers

Enter the server, port and security under **Server details**:

| Security | Usual port |
|---|---|
| STARTTLS | 587 |
| SSL/TLS | 465 |
| None (trusted networks only) | 25 |

Leave the address and password empty for a relay that doesn't ask for them.

## Setting it in the configuration instead

The `FLEETWARDEN_SMTP_*` settings ([Configuration](configuration.md)) take priority over the Email page. The page then
shows them but cannot change them.

## When an email fails

The Email page and the test show the reason in plain words, for example:

| Message | What to do |
|---|---|
| The mail server refused the user name or password | Check the password. Gmail and Microsoft 365 need an app password. |
| The mail server wants a user name and password | Fill in the address and password |
| Nothing answers at *host:port* | Check the server name and port, and that a firewall allows it |
| The server name is not known | Check the spelling of the server name |
