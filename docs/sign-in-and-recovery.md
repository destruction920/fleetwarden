# Sign-in and account recovery

## Sign-in policy

Administrators set the policy under **Users and roles > Sign-in policy**.

| Setting | Default |
|---|---|
| Minimum password length | 12 characters |
| Character kinds required (lower case, upper case, digits, symbols) | 3 |
| Refuse common passwords and the person's own name | on |
| Previous passwords that cannot be reused | 5 |
| Password expiry | never (current NIST guidance) |
| Lockout | 15 minutes after 5 wrong attempts |
| Idle sign-out | 30 minutes |
| Longest session | 12 hours |
| Two-factor sign-in | off; can be required for administrators or for everyone |
| Who can get an account | invitation only; can also allow access requests, which an administrator approves |

Passwords are stored only as salted hashes. Each sign-in, failed attempt, lockout and change is recorded in the
**Activity log**.

## Two-factor sign-in

Each person can turn it on under **My account**, using any authenticator app. When it is turned on, the portal shows
ten one-time recovery codes. Each code works once in place of the app.

## Forgotten password

Try these in order.

### 1. Recovery key

Each account gets a recovery key when it is created. It is a 20-character code shown once. To use it, choose
**Forgot password? > Use my recovery key** on the sign-in page. It needs no email and no administrator. The key works
once, and a new one is shown straight away. You can also make a new key under **My account > Recovery key**.

### 2. Email link

When the portal can send email ([Email](email.md)), **Forgot password?** sends a one-time link that expires.

### 3. An administrator

Under **Users and roles**, an administrator opens the person and chooses **Send a reset link** or **Set a temporary
password**. A temporary password must be changed at the next sign-in.

### 4. The command line on the portal's computer

This is for when nobody can sign in, for example when the only administrator has lost both password and key. These
commands only work on the computer that runs the portal, so being able to run them proves authority.

```text
fleetwarden set-password <user>     type a new password
fleetwarden reset-password <user>   print a one-time link instead
fleetwarden unlock <user>           end a lockout
fleetwarden mfa-reset <user>        turn off two-factor sign-in (lost phone and codes)
```

On Windows, run `fleetwarden.cmd` in the program folder from a command prompt opened as administrator. See
[Command line](command-line.md).

## The setup code

When the first administrator account is created from another computer, the portal asks for a setup code. The code
is in `runtime/setup_code.txt` in the data folder, and it's also printed in the log when the portal starts. It stops
working once the account exists.
