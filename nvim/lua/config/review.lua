-- Review the current branch in normal buffers: gitsigns diffs every buffer
-- against the commit the branch split off from, so the LSP keeps working.
local M = {}

local enabled = false
local base ---@type string?
-- Side-by-side layout: the merge-base version of the file sits in a vertical
-- split next to {src_win}, and follows whatever buffer {src_win} shows.
local split = false
local src_win ---@type integer?
local split_group = vim.api.nvim_create_augroup("ReviewSplit", { clear = true })

-- The commit where HEAD split off the remote default branch, i.e. the base
-- GitHub uses for a PR diff.
local function merge_base()
  for _, ref in ipairs({ "origin/HEAD", "origin/main", "origin/master" }) do
    local out = vim.system({ "git", "merge-base", ref, "HEAD" }, { text = true }):wait()
    if out.code == 0 then
      return vim.trim(out.stdout)
    end
  end
  vim.notify("review: no origin/HEAD, origin/main or origin/master to diff against", vim.log.levels.ERROR)
end

local function set_inline(on)
  local gs = require("gitsigns")
  gs.toggle_linehl(on)
  gs.toggle_word_diff(on)
  gs.toggle_deleted(on)
end

-- The lines of {relpath} at {rev}, or nil and git's error if it didn't exist
-- there.
local function show(rev, root, relpath)
  local out = vim.system({ "git", "show", rev .. ":" .. relpath }, { cwd = root, text = true }):wait()
  if out.code ~= 0 then
    return nil, vim.trim(out.stderr)
  end
  local lines = vim.split(out.stdout, "\n", { plain = true })
  if lines[#lines] == "" then
    table.remove(lines)
  end
  return lines
end

-- A read-only scratch buffer named {name} holding {lines}.
local function scratch(name, lines, relpath, listed)
  local buf = vim.api.nvim_create_buf(listed, true)
  vim.api.nvim_buf_set_name(buf, name)
  vim.api.nvim_buf_set_lines(buf, 0, -1, false, lines)
  vim.bo[buf].modifiable = false
  vim.bo[buf].filetype = vim.filetype.match({ filename = relpath, buf = buf }) or ""
  return buf
end

local function base_name(rev, relpath)
  return ("review://%s/%s"):format(rev:sub(1, 8), relpath)
end

-- Closes the base-version windows in this tab and takes {src_win} out of
-- diff mode.
local function close_split()
  for _, win in ipairs(vim.api.nvim_tabpage_list_wins(0)) do
    local name = vim.api.nvim_buf_get_name(vim.api.nvim_win_get_buf(win))
    if win ~= src_win and vim.wo[win].diff and vim.startswith(name, "review://") then
      vim.api.nvim_win_close(win, false)
    end
  end
  if src_win and vim.api.nvim_win_is_valid(src_win) then
    vim.api.nvim_win_call(src_win, vim.cmd.diffoff)
  end
end

-- Opens the base version of the current file to the left and diffs the two.
-- A file added on this branch diffs against an empty buffer.
local function open_split()
  local path = vim.fn.resolve(vim.api.nvim_buf_get_name(0))
  local root = vim.fs.root(path, ".git")
  if not root then
    return
  end
  local relpath = assert(vim.fs.relpath(root, path))
  local name = base_name(base, relpath)
  local buf = vim.fn.bufnr(name)
  if buf == -1 then
    buf = scratch(name, show(base, root, relpath) or {}, relpath, false)
    vim.bo[buf].bufhidden = "wipe"
  end
  vim.cmd.diffthis()
  vim.cmd(("vertical leftabove sbuffer %d"):format(buf))
  vim.cmd.diffthis()
  vim.cmd.wincmd("p")
end

local function apply_layout()
  vim.api.nvim_clear_autocmds({ group = split_group })
  close_split()
  src_win = nil
  set_inline(enabled and not split)
  if enabled and split then
    src_win = vim.api.nvim_get_current_win()
    vim.api.nvim_create_autocmd("BufWinEnter", {
      group = split_group,
      desc = "Move the review split to the new file",
      callback = function()
        if vim.api.nvim_get_current_win() ~= src_win then
          return
        end
        close_split()
        if vim.bo.buftype == "" then
          open_split()
        end
      end,
    })
    if vim.bo.buftype == "" then
      open_split()
    end
  end
end

function M.toggle()
  local gs = require("gitsigns")
  local msg = "review: off"
  if enabled then
    gs.reset_base(true)
  else
    base = merge_base()
    if not base then
      return
    end
    gs.change_base(base, true)
    msg = "review: diffing against " .. base:sub(1, 8)
  end
  enabled = not enabled
  apply_layout()
  vim.notify(msg)
end

-- Switches review mode between inline highlights and a side-by-side split.
function M.toggle_split()
  if not enabled then
    vim.notify("review: not on", vim.log.levels.WARN)
    return
  end
  split = not split
  apply_layout()
  vim.notify(split and "review: side by side" or "review: inline")
end

-- Shows a file deleted since {rev} in a read-only scratch buffer holding its
-- content at {rev}.
local function open_deleted(rev, root, relpath)
  local name = base_name(rev, relpath)
  local buf = vim.fn.bufnr(name)
  if buf == -1 then
    local lines, err = show(rev, root, relpath)
    if not lines then
      vim.notify("review: " .. err, vim.log.levels.ERROR)
      return
    end
    buf = scratch(name, lines, relpath, true)
  end
  vim.api.nvim_set_current_buf(buf)
end

function M.files()
  local base = merge_base()
  if base then
    local fzf = require("fzf-lua")
    fzf.git_diff({
      ref = base,
      actions = {
        ["enter"] = function(selected, opts)
          local existing = {}
          for _, entry in ipairs(selected) do
            local abs = vim.fs.abspath(fzf.path.entry_to_file(entry, opts).path)
            if vim.uv.fs_stat(abs) then
              table.insert(existing, entry)
            else
              open_deleted(base, opts.cwd, assert(vim.fs.relpath(opts.cwd, abs)))
            end
          end
          if #existing > 0 then
            fzf.actions.file_edit_or_qf(existing, opts)
          end
        end,
      },
      -- The preview reads the path from the entry's last field, which
      -- `path.filename_first` splits into "name<tab>dir".
      formatter = false,
      -- `--` lets git diff files deleted from the working tree.
      preview = "git diff {ref} -- {file}",
    })
  end
end

return M
