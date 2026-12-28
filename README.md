okay # LinkedIn messaging proof of concept

## Send the three named messages

`linkedin_send_messages.py` contains only the three recipients and exact texts supplied in this request. It verifies each profile and compose recipient, uses fixed waits, and makes at most one Send click per message. `linkedin_named_message_results.csv` records send attempts so later runs skip any message that may already have been sent. Screenshots go under `screenshots\`.

## Run on Windows

1. Start Chrome with remote debugging enabled on port `9222`, sign in to LinkedIn manually, and leave that Chrome session open. CDP must be enabled when Chrome starts. For a separate Chrome profile, a typical Command Prompt command is:

   ```cmd
   "%ProgramFiles%\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="%LOCALAPPDATA%\Chrome-CDP-LinkedIn"
   ```

   Sign in manually in that window. If Chrome is already running without CDP, close it before launching this command.
2. Open Command Prompt in this folder.
3. Install the dependency:

   ```cmd
   py -m pip install -r requirements.txt
   ```

4. Run the three-message script:

   ```cmd
   py linkedin_send_messages.py
   ```

The script stops on security prompts or ambiguous profile/composer controls. It does not add randomized mouse movement or retry a Send click.

`linkedin_test.py` remains the original single-message feasibility check. Its results are in `linkedin_test_results.csv`.
