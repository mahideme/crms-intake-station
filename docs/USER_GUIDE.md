# CRMS: guide for office staff

CRMS keeps each child's photos and yearly record. One computer in the office is the **main
computer**: it keeps the records. The other office computers connect to it.

**Only want to try it?** Double-click **Try CRMS** in the CRMS folder and press **Organizer**. It uses
made-up children and needs none of the steps below.

## 1. Installing (once, by the person who looks after the computers)

**Main computer**

1. Install PostgreSQL from postgresql.org/download/windows. Write down the password you choose.
2. Download CRMS (green **Code** button, **Download ZIP** on GitHub) and unzip it to `C:\CRMS\app`.
3. Double-click **Install CRMS**. Answer **Yes** to "Is this the MAIN CRMS computer?".
   If other computers will use CRMS, answer **Yes** to the next question too.
4. Open **CRMS** from the desktop icon. The setup asks for:
   - the PostgreSQL password from step 1 (used once, not saved),
   - where to keep photos (a disk with plenty of space),
   - **where to keep backups**: an external drive or a second disk,
   - the first admin's name and password,
   - then it shows the **bank key**. Save it to a USB stick and lock it away. Without it the
     bank numbers can't be read.
5. If you said other computers will use CRMS, a message shows the address (like
   `https://OFFICE-PC:8000`) and the file `crms.crt`. Copy `crms.crt` to a USB stick.

**Other office computers**

1. Unzip CRMS to `C:\CRMS\app` and double-click **Install CRMS**. Answer **No** to "main computer".
2. Open **CRMS**. Type the main computer's name (like `OFFICE-PC`) and choose the `crms.crt` file.

To change the server later, press **Connect to a server…** on the sign-in window, or **Settings**, **Change
server…**. CRMS tests the connection before it saves it.

## 2. Every day

Sign in with your user name and password. The first time, you choose your own password.
CRMS opens on the screen for your job.

**Organizers**

1. **Classification**: type your area, press **Choose folder…** and pick the folder of new
   photos. Select pictures and press **1: Child Photos** (or the key 1). **Sort automatically**
   does a first guess; always look it over.
2. **Pair & Assign ID**: press **Match photos**. For each child check that the code card photo
   and the child photo belong together, type the number on the card, and press
   **Correct, next child** (or Enter). Then press **Send checked children**.
3. **Batches**: when all photos of a batch are in, choose it and press **Finish adding photos**.
   Then choose an employee and press **Give to this employee**. The list shows how far each
   batch has got.
4. **Verify Photos**: compare this year's photo with earlier ones and press **Match**, or say
   what is wrong.
5. **Bank Check**: a change to an account number is typed by one person and checked by another,
   who types the number again from the bank book.

**Employees**

1. **My work** shows the batches given to you. Choose one: CRMS shows one child at a time.
2. If the photos are right, press **Done: the photos are right**. If not, choose the problem,
   add a word if needed and press **Report a problem**. The next child appears by itself.
3. **Verify Photos** lists children who need a new photo. Choose one and press
   **Upload new photo**.

**Admins**

- **Users**: add people, reset a forgotten password (they choose a new one at sign-in), switch an
  account off, or change their role or area. Every organizer and employee needs an area.
- **Import Excel**: brings the office's Excel lists into CRMS, so nobody types children one by one.
  Choose what is in the file (area list, bank accounts or child information), then the file. CRMS
  checks every row and shows what it would add, change or leave out. Nothing is saved until you
  press **Import**. The first time, import areas, then bank accounts, then children. Bank numbers
  that look wrong wait in **Bank Check**. You can import a corrected file again: children
  are updated, not doubled.
- **Dashboard**: progress per area, Excel and PDF exports, and the **last good backup**. If that
  line is red, check the backup drive is connected.

## 3. Backups and updates

- Every night at 23:00 the main computer copies the records and photos to the backup folder
  and checks the copy. The Dashboard says when the last good backup was.
- An admin can choose the backup folder and press **Back up now** in **Settings**. The folder is on the
  main computer.
- Keep the backup drive connected. Once a week, copy the backup folder to a second place.
- **To update CRMS**: download the new ZIP, unzip it, copy what is inside over `C:\CRMS\app`
  (say yes to replace files), and double-click **Install CRMS** again on every computer, main computer first. On the
  main computer it may ask for the PostgreSQL password once, to update the tables. Your
  settings, certificate and photos are kept.

## 4. When something goes wrong

| Message | What to do |
|---|---|
| Can't reach the CRMS server | Check the main computer is on and on the office network. Restart it if needed: CRMS starts by itself. |
| You were signed out after 30 minutes | Sign in again. Your sorting and pairing work on this computer is kept. |
| This account is locked for 15 minutes | Wait, or ask an admin to reset the password. |
| Your account can't do this | That screen is for another job. Ask an admin if you need it. |
| Backups are not set up / Last good backup: 3 days ago | Connect the backup drive. If it stays red, an admin opens **Settings**, checks the backup folder and presses **Back up now**. |
| Something went wrong in CRMS | Send the admin the file `C:\CRMS\app\logs\desktop-errors.log`. |
